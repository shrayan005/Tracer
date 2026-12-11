"""
Embeddings (step 7.6a): text -> a list of numbers whose closeness means "similar meaning".

Behind a small Embedder interface, so the model can be swapped (the index remembers which model made each
vector). Gemini's REST API, batches of 100. Gemini returns vectors that are NOT unit length at 768
dimensions (measured: length 0.59), so they are normalised here: cosine distance then behaves.

Task types: Gemini embeds a passage and a question differently on purpose (RETRIEVAL_DOCUMENT /
RETRIEVAL_QUERY), which makes question -> passage search better than plain similarity.
Every request is logged like an LLM call (purpose "embed"): its dollars count toward gemini's daily budget
(not the token budgets, which are for chat models).

Free-tier limit (measured, Google's own 429 message): 100 embedded TEXTS per minute per model, and a batch of
100 counts as 100. So every text takes a token of the shared rate limit "embed:gemini" (limits/, one count for
every process: at most 90 in any minute by default), and on a 429 it waits as long as Google says (RetryInfo).
The key is PAID (10 Dec 2026): each request records its cost and first checks gemini's daily dollar budget.
"""

import asyncio
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

import httpx

from app.common.logging import get_logger
from app.common.tracing import span
from app.common.tracing import wait as traced_wait
from app.domain.errors import ProviderError, ProviderRateLimited, ProviderRejected, ProviderUnavailable
from app.domain.schemas import LlmCallRecord
from app.integrations.limits.budget import DailyBudget
from app.integrations.limits.rate_limiter import RateLimiter
from app.integrations.llm.run_context import current_run_id, current_user_id

log = get_logger(__name__)
Task = Literal["document", "query"]
TASK_TYPES = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
BATCH = 100                      # the API's limit per request
MAX_WAIT = 60.0                  # never wait longer than this for a retry: fail fast instead
UsageSink = Callable[[LlmCallRecord], Awaitable[None]]


RATE = "embed:gemini"            # the rate-limit name (DEFAULT_RATE_LIMITS in config.py): one token per TEXT


class Embedder(Protocol):
    name: str                    # e.g. "gemini-embedding-001:768": stored with every vector
    dimensions: int

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]: ...


def normalise(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length else vector


class GeminiEmbedder:
    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = "gemini-embedding-001",
                 dimensions: int = 768, usage_sink: UsageSink | None = None, max_retries: int = 4,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, limiter: RateLimiter | None = None,
                 budget: DailyBudget | None = None, price_per_m: float | None = None):
        self.client, self.api_key, self.model, self.dimensions = client, api_key, model, dimensions
        self.name = f"{model}:{dimensions}"
        self.usage_sink, self.max_retries, self._sleep = usage_sink, max_retries, sleep
        self.limiter, self.budget, self.price_per_m = limiter, budget, price_per_m   # None: not limited / priced
        rate = limiter.rate(RATE) if limiter else None
        self.batch = min(BATCH, rate.burst) if rate else BATCH

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]:
        vectors: list[list[float]] = []
        start = 0
        while start < len(texts):
            # pace: never faster than the rate limit, but send what fits NOW instead of waiting for a full batch
            want = min(self.batch, len(texts) - start)
            granted = await self.limiter.acquire_up_to(RATE, want) if self.limiter else want   # (a long wait
            # is announced in the job's progress by the limiter)
            vectors += await self._batch(texts[start:start + granted], task)
            start += granted
        return vectors

    async def _batch(self, texts: list[str], task: Task) -> list[list[float]]:
        body = {"requests": [{"model": f"models/{self.model}", "content": {"parts": [{"text": t}]},
                              "taskType": TASK_TYPES[task], "outputDimensionality": self.dimensions}
                             for t in texts]}
        for attempt in range(1, self.max_retries + 2):
            if self.budget is not None:                          # paid key: stop when today's dollars are spent
                await self.budget.check_provider("gemini")
            if attempt > 1 and self.limiter is not None:         # embed() took the tokens for the first try
                await self.limiter.acquire(RATE, cost=len(texts))
            started = time.perf_counter()
            try:
                with span(f"embed {len(texts)} texts", kind="embed", texts=len(texts), task=task, attempt=attempt):
                    vectors = await self._post(body, len(texts))
            except ProviderError as error:
                await self._record(texts, attempt, started, error)
                if not error.retryable or attempt > self.max_retries:
                    raise
                wait = error.retry_after or min(60.0, 5.0 * 2 ** attempt)
                if wait > MAX_WAIT:      # measured (7.7): an unbounded wait hung a run for 15+ minutes
                    raise ProviderRateLimited("gemini-embed", f"Google asks to wait {wait:.0f}s (quota used up?)",
                                              status=429, retry_after=wait) from error
                log.warning("embedding: %s, retry %d in %.0fs", error, attempt, wait)
                await traced_wait(self._sleep, wait, "embedding rate limit", attempt=attempt)
                continue
            await self._record(texts, attempt, started)
            return [normalise(v) for v in vectors]
        raise AssertionError("unreachable")

    async def _post(self, body: dict, expected: int) -> list[list[float]]:
        try:
            response = await self.client.post(URL.format(model=self.model), json=body,
                                              headers={"x-goog-api-key": self.api_key}, timeout=60)
        except httpx.HTTPError as e:
            raise ProviderUnavailable("gemini-embed", f"network error: {e}") from e
        if response.status_code == 429:
            raise ProviderRateLimited("gemini-embed", "rate limited", status=429, retry_after=retry_delay(response))
        if response.status_code >= 500:
            raise ProviderUnavailable("gemini-embed", f"HTTP {response.status_code}", status=response.status_code)
        if response.status_code >= 400:
            raise ProviderRejected("gemini-embed", f"HTTP {response.status_code}: {response.text[:200]}",
                                   status=response.status_code)
        vectors = [e.get("values") or [] for e in response.json().get("embeddings", [])]
        if len(vectors) != expected or any(len(v) != self.dimensions for v in vectors):
            raise ProviderUnavailable("gemini-embed", f"expected {expected} vectors of {self.dimensions} numbers")
        return vectors

    async def _record(self, texts: list[str], attempt: int, started: float, error: ProviderError | None = None):
        if self.usage_sink is None:
            return
        tokens = sum(len(t) for t in texts) // 4         # the API doesn't report tokens: ~4 characters per token
        cost = None if error or self.price_per_m is None else round(tokens / 1e6 * self.price_per_m, 6)
        if self.budget is not None and not error:
            self.budget.spent("gemini", current_user_id(), tokens, cost, chat=False)
        await self.usage_sink(LlmCallRecord(
            purpose="embed", provider="gemini", model=self.model, status="error" if error else "ok",
            attempt=attempt, input_tokens=0 if error else tokens,
            latency_ms=int((time.perf_counter() - started) * 1000), cost_usd=cost,
            error=str(error)[:500] if error else None, run_id=current_run_id(), user_id=current_user_id()))


def retry_delay(response: httpx.Response) -> float | None:
    """How long Google asks us to wait: the Retry-After header, or RetryInfo.retryDelay ("25s") in the body."""
    header = response.headers.get("retry-after")
    if header and header.isdigit():
        return float(header)
    try:
        for detail in response.json().get("error", {}).get("details", []):
            if detail.get("@type", "").endswith("RetryInfo"):
                match = re.fullmatch(r"([\d.]+)s", str(detail.get("retryDelay", "")))
                if match:
                    return float(match.group(1)) + 1
    except ValueError:
        pass
    return None
