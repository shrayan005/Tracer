"""
LLM gateway: the ONE entry point every service uses to talk to LLMs.

Reliability rules:
  1. Try providers in order (e.g. groq -> openrouter -> gemini).
  2. Temporary error (429, 5xx, timeout) -> wait (exponential backoff + jitter,
     or the provider's Retry-After) and retry the SAME provider, up to max_retries.
  3. Permanent error for that provider (bad key, unknown model, bad request)
     -> skip straight to the NEXT provider.
  4. Every attempt (ok or error) is reported to the usage sink -> llm_calls table.
  5. If every provider fails -> AllProvidersFailed.

stream() (SSE step 3) sends the text piece by piece as the model writes it. The same rules apply until
the FIRST piece arrives (retry, switch, fall back); after that the user is already reading this
provider's words, so a break is an error (StreamInterrupted), never a silent switch to another model.

complete_structured() adds: ask for JSON, validate with a Pydantic schema, and
if invalid, send the validation error back and ask again (learned in P9).

Switch instead of waiting (switch_after_s): if a provider asks us to wait longer than this
(e.g. Groq's free tier says "Retry-After: 18s") and another provider is still untried, try that one
now. The skipped provider is kept as a last resort, so a long wait never becomes a failure.

Routes (per-task provider order): `routes={"summarize": ["gemini"]}` makes summary calls try
gemini FIRST, then the normal order as fallback. Spreading tasks over providers spreads the load
over several free-tier rate limits (e.g. screening on groq, summaries on gemini).

Circuit breaker (5 Dec 2026, `health`: app/integrations/llm/health.py): the gateway REMEMBERS failures that
waiting won't fix soon, across calls and processes, and skips those providers without trying:
  - a DAILY quota used up -> no retry; blocked until the time it names (else day_block_s)
  - a request bigger than the per-minute limit ("too_big") -> no retry; the next provider (no block)
  - 401/403/404 (bad key, removed model) -> blocked for dead_block_s
  - a wait longer than this call may wait -> blocked for that wait (other calls skip it too)
  - still failing after every retry -> blocked for busy_block_s
If every provider is blocked for longer than max_wait_s, AllProvidersBusy is raised at once, saying when the
first one is free again: a job then stops with that message instead of retrying for minutes.

Rate limits and budgets (10 Dec 2026, app/integrations/limits/):
  - every attempt first takes a token of "llm:<provider>" (shared by every process). A wait longer than the
    call may wait for that provider is treated like a long Retry-After: the next provider is tried first.
  - before every call: the day's token budgets (global, this user). Used up -> BudgetExceededError: a running
    job stops here instead of spending on.
  - a provider whose daily DOLLAR budget is spent (paid keys) is skipped; all of them -> BudgetExceededError.
"""

import asyncio
import hashlib
import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.common.logging import get_logger
from app.common.tracing import annotate, span
from app.common.tracing import wait as traced_wait
from app.domain.errors import (AllProvidersBusy, AllProvidersFailed, BudgetExceededError, ProviderError,
                               ProviderRateLimited, ProviderRejected, StreamInterrupted, StructuredOutputError)
from app.domain.schemas import LlmCallRecord, LlmResult
from app.integrations.limits.budget import DailyBudget
from app.integrations.limits.rate_limiter import RateLimiter
from app.integrations.llm.health import Block, ProviderHealth
from app.integrations.llm.providers import ChatProvider, ProviderResponse
from app.integrations.llm.run_context import current_run_id, current_user_id

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)
# an ok call's note in llm_calls.error when the provider served part of the prompt from its cache:
# "cached_tokens=1234" (query: error LIKE 'cached_tokens=%')
CACHED_NOTE = "cached_tokens="
UsageSink = Callable[[LlmCallRecord], Awaitable[None]]   # async: saving to the DB is awaited
# one try against one provider: (provider, attempt number, start time) -> a result, or raises ProviderError
Attempt = Callable[[ChatProvider, int, float], Awaitable[Any]]


@dataclass
class _Call:
    """One complete() request, shared by every provider attempt (so attempts and errors add up)."""
    messages: list[dict]
    purpose: str
    max_tokens: int
    temperature: float | None
    json_mode: bool
    run_id: int | None
    attempts: int = 0
    errors: list[ProviderError] = field(default_factory=list)


class LlmGateway:
    def __init__(self, providers: list[ChatProvider], *, usage_sink: UsageSink | None = None,
                 max_retries: int = 2, backoff_base_s: float = 1.0, backoff_max_s: float = 20.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 routes: dict[str, list[str]] | None = None, switch_after_s: float | None = None,
                 wait_for: dict[str, float] | None = None, trace_purposes: set[str] | None = None,
                 trace_max_chars: int = 20000, health: ProviderHealth | None = None,
                 max_wait_s: float | None = None, day_block_s: float = 3600.0, dead_block_s: float = 6 * 3600.0,
                 busy_block_s: float = 60.0, limiter: RateLimiter | None = None, budget: DailyBudget | None = None):
        self.providers = providers
        self.limiter = limiter            # None: no rate limits ("llm:<provider>" tokens)
        self.budget = budget              # None: no daily budgets checked per call
        self.health = health              # None: no circuit breaker (every call starts from zero, as before)
        self.max_wait_s = max_wait_s      # the longest a call waits for a busy provider (None: no limit)
        self.day_block_s = day_block_s    # a daily quota whose reset time the provider didn't say
        self.dead_block_s = dead_block_s  # bad key / removed model (a new key or model is not blocked by it)
        self.busy_block_s = busy_block_s  # still failing after every retry
        self.trace_purposes = set(trace_purposes or ())   # these steps also save prompt + answer text
        self.trace_max_chars = trace_max_chars
        self.routes = routes or {}     # purpose -> provider names to try first
        self.switch_after_s = switch_after_s   # asked to wait longer than this? try the next provider first
        # purpose -> seconds: tasks whose QUALITY depends on the routed model wait longer before switching
        # (measured 6.6: connections fell from 83% to ~30% recall when a busy groq was swapped for flash-lite)
        self.wait_for = wait_for or {}
        self.usage_sink = usage_sink
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self._sleep = sleep   # injectable so tests don't really wait

    @property
    def provider_names(self) -> list[str]:
        return [p.name for p in self.providers]

    def providers_for(self, purpose: str) -> list[ChatProvider]:
        """The route's providers first (only ones that exist), then all others in the normal order."""
        by_name = {p.name: p for p in self.providers}
        first = [by_name[name] for name in self.routes.get(purpose, []) if name in by_name]
        return first + [p for p in self.providers if p not in first]

    async def aclose(self) -> None:
        """Close every provider's HTTP connections (call when the app or CLI shuts down)."""
        for provider in self.providers:
            close = getattr(provider, "aclose", None)   # test fakes may not have one
            if close is not None:
                await close()

    # ---------- plain text ----------

    async def complete(self, messages: list[dict], *, purpose: str, max_tokens: int = 2000,
                       temperature: float | None = None, json_mode: bool = False,
                       run_id: int | None = None) -> LlmResult:
        call = self._call(messages, purpose, max_tokens, temperature, json_mode, run_id)

        async def once(provider: ChatProvider, attempt: int, start: float) -> LlmResult:
            response = await provider.chat(call.messages, max_tokens=call.max_tokens,
                                           temperature=call.temperature, json_mode=call.json_mode)
            result = await self._finished(call, provider, attempt, start, response)
            annotate(input_tokens=result.input_tokens, output_tokens=result.output_tokens + result.thinking_tokens)
            return result                                    # (annotate: this attempt's span gets the tokens)

        with span(f"llm {purpose}", kind="llm", purpose=purpose):    # the job timeline (tracing.py)
            return await self._run(call, once)

    # ---------- streamed text ----------

    async def stream(self, messages: list[dict], *, purpose: str, max_tokens: int = 2000,
                     temperature: float | None = None, json_mode: bool = False,
                     run_id: int | None = None) -> AsyncIterator[str | LlmResult]:
        """Text pieces (str) as the model writes them, then ONE LlmResult (the whole text, tokens, cost).
        Retries and fallback work as in complete() until the first piece arrives."""
        call = self._call(messages, purpose, max_tokens, temperature, json_mode, run_id)

        async def open_stream(provider: ChatProvider, attempt: int, start: float):
            pieces = provider.stream(call.messages, max_tokens=call.max_tokens,
                                     temperature=call.temperature, json_mode=call.json_mode)
            try:
                first = await anext(pieces)          # most failures (429, bad key, 5xx) happen before this
            except BaseException:
                await pieces.aclose()
                raise
            return provider, attempt, start, first, pieces

        # the span ends at the FIRST piece: a span must not stay open across the yields below
        with span(f"llm {purpose} (until first piece)", kind="llm", purpose=purpose, stream=True):
            provider, attempt, start, first, pieces = await self._run(call, open_stream)
        written: list[str] = []
        finished = False
        try:
            item = first
            while True:
                if isinstance(item, ProviderResponse):
                    finished = True
                    yield await self._finished(call, provider, attempt, start, item)
                    return
                written.append(item)
                yield item
                try:
                    item = await anext(pieces)
                except StopAsyncIteration:           # a provider must end with its ProviderResponse
                    raise StreamInterrupted(provider.name, "the stream ended without its usage") from None
                except ProviderError as error:
                    finished = True                  # recorded here, as an error
                    await self._record(call.purpose, provider, attempt, start, call.run_id, error=error)
                    raise StreamInterrupted(provider.name, str(error)) from error
        finally:
            await pieces.aclose()
            if not finished:
                # the reader stopped early (the user left): the model still worked, so it still counts.
                # The provider's own token count never came: estimate ~4 characters per token.
                await self._record_estimate(call, provider, attempt, start, "".join(written))

    def stream_json(self, messages: list[dict], schema: type[BaseModel], *, purpose: str,
                    max_tokens: int = 4000, temperature: float | None = 0) -> AsyncIterator[str | LlmResult]:
        """stream(), asking for JSON matching `schema` (as complete_structured does). The caller reads the
        pieces and validates the whole text at the end: a stream can't be re-asked once it has been shown."""
        return self.stream(_with_schema_instruction(messages, schema), purpose=purpose, max_tokens=max_tokens,
                           temperature=temperature, json_mode=True)

    # ---------- shared by complete() and stream() ----------

    def _call(self, messages, purpose, max_tokens, temperature, json_mode, run_id) -> "_Call":
        # an explicit run_id wins; otherwise the run scope we're in (an eval run, later a job), if any
        return _Call(messages, purpose, max_tokens, temperature, json_mode,
                     run_id if run_id is not None else current_run_id())

    async def _run(self, call: "_Call", once: Attempt) -> Any:
        """Providers in order, retries, switch-instead-of-wait, last resorts (rules 1-5 at the top), skipping
        blocked providers (circuit breaker)."""
        purpose = call.purpose
        if self.budget is not None:                          # the day's token budgets: stop before spending
            await self.budget.check(current_user_id())
        order = await self._within_budget(self.providers_for(purpose))
        deferred: list[tuple[ChatProvider, float]] = []     # (provider, when it is free: monotonic) for a long wait
        most = self._most_wait()

        for i, provider in enumerate(order):
            is_last = i == len(order) - 1
            # Switch instead of waiting: if this provider asks for a long wait and another provider
            # is still untried, move on now and come back to this one only if all others fail.
            switch_over = None if is_last else self.wait_for.get(purpose, self.switch_after_s)
            block = await self._blocked(provider)
            if block is not None:
                left = block.left()
                if block.kind in ("minute", "busy") and left <= (most if switch_over is None else switch_over):
                    # blocked only a moment longer: wait here, as for a short Retry-After
                    await traced_wait(self._sleep, left, f"{provider.name} {block.kind} limit", provider=provider.name)
                else:
                    self._skip(provider, block)
                    if block.kind in ("minute", "busy"):
                        deferred.append((provider, time.monotonic() + left))
                    continue
            result, wait = await self._try_provider(provider, call, switch_over, once)
            if result is not None:
                return result
            if wait is not None:
                deferred.append((provider, time.monotonic() + wait))

        for provider, ready in sorted(deferred, key=lambda d: d[1]):    # last resort: wait after all
            wait = round(max(0.0, ready - time.monotonic()), 2)    # minus the time the other providers took
            if wait > most:
                log.warning("%s is free again in %.0fs: longer than a call waits (%.0fs)", provider.name, wait, most)
                continue
            log.warning("all other providers failed; waiting %.1fs for %s", wait, provider.name)
            await traced_wait(self._sleep, wait, "rate limit (all other providers failed)", provider=provider.name)
            result, _ = await self._try_provider(provider, call, None, once)
            if result is not None:
                return result

        await self._raise_failed(call, order)

    def _most_wait(self) -> float:
        return float("inf") if self.max_wait_s is None else self.max_wait_s

    async def _within_budget(self, order: list[ChatProvider]) -> list[ChatProvider]:
        """The providers whose daily dollar budget is not spent (paid keys). None left: BudgetExceededError."""
        if self.budget is None:
            return order
        over = {p.name: why for p in order if (why := await self.budget.provider_over(p.name))}
        if not over:
            return order
        for name, why in over.items():
            log.warning("skipping %s: %s", name, why)
            annotate(**{f"skipped_{name}": "daily budget"})
        left = [p for p in order if p.name not in over]
        if not left:
            raise BudgetExceededError("; ".join(over.values()) + ": it resets at midnight UTC",
                                      retry_after=self.budget.seconds_to_reset())
        return left

    async def _rate_wait(self, provider: ChatProvider) -> float:
        """Take a token of this provider's rate limit: 0.0, or the seconds until one is there (nothing taken)."""
        if self.limiter is None:
            return 0.0
        try:
            return await self.limiter.try_acquire(f"llm:{provider.name}")
        except Exception:                                  # noqa: BLE001 (a limiter fault must never break a call)
            log.exception("rate limiter failed")
            return 0.0

    async def _blocked(self, provider: ChatProvider) -> Block | None:
        if self.health is None:
            return None
        try:
            return await self.health.blocked(provider)
        except Exception:                                  # noqa: BLE001 (the breaker must never break a call)
            log.exception("provider health check failed")
            return None

    async def _block(self, provider: ChatProvider, kind: str, seconds: float, error: ProviderError) -> None:
        if self.health is None:
            return
        try:
            await self.health.block(provider, kind, seconds, str(error))
        except Exception:                                  # noqa: BLE001
            log.exception("could not block provider %s", provider.name)

    def _skip(self, provider: ChatProvider, block: Block) -> None:
        log.info("skipping %s: %s", provider.name, block.describe())
        annotate(**{f"skipped_{provider.name}": f"{block.kind} limit, {block.left():.0f}s left"})   # job timeline

    async def _raise_failed(self, call: "_Call", order: list[ChatProvider]):
        """Nothing answered. If providers are blocked: AllProvidersBusy, with when they are free again."""
        blocks = [b for p in order if (b := await self._blocked(p)) is not None]
        if not blocks:
            raise AllProvidersFailed(call.errors)
        others = [p.name for p in order if p.name not in {b.provider for b in blocks}]
        message = ("The AI providers are at their limits right now. "
                   + "; ".join(b.describe() for b in blocks)
                   + (f"; {', '.join(others)}: failed" if others else "") + ".")
        soon = [b.left() for b in blocks if b.kind != "dead"]
        raise AllProvidersBusy(call.errors, message, free_in=min(soon) if soon else None)

    async def _try_provider(self, provider: ChatProvider, call: "_Call", switch_over: float | None,
                            once: Attempt) -> tuple[Any | None, float | None]:
        """
        Try ONE provider (first try + retries) with `once`. Returns (result, None) on success,
        (None, wait) if it asked for a wait longer than `switch_over` (caller may switch),
        or (None, None) if it failed for good.
        """
        most = switch_over if switch_over is not None else self._most_wait()
        for attempt in range(1, self.max_retries + 2):     # first try + retries
            # our own rate limit first (every attempt is a request): a short wait here, a long one -> switch
            while (wait := await self._rate_wait(provider)) > 0:
                if wait > most:
                    log.info("%s: rate limit full for %.1fs: trying the next provider first", provider.name, wait)
                    return None, wait
                await traced_wait(self._sleep, wait, f"rate limit llm:{provider.name}", provider=provider.name)
            call.attempts += 1
            start = time.perf_counter()
            try:
                # one span per try; a ProviderError leaving the block marks it as an error
                with span(f"{provider.name} #{attempt}", kind="attempt", provider=provider.name,
                          model=provider.model, purpose=call.purpose):
                    return await once(provider, attempt, start), None
            except ProviderError as error:
                await self._record(call.purpose, provider, attempt, start, call.run_id, error=error)
                call.errors.append(error)
                limit = getattr(error, "limit", None) if isinstance(error, ProviderRateLimited) else None
                if limit == "day":                     # used up for today: a retry would only fail again
                    named = error.retry_after if error.retry_after and error.retry_after >= 60 else None
                    await self._block(provider, "day", named or self.day_block_s, error)
                    return None, None
                if limit == "too_big":                 # this request can never fit this provider's limit
                    log.warning("%s: the request is bigger than its limit, trying the next provider", provider.name)
                    return None, None
                if isinstance(error, ProviderRejected) and error.status in (401, 403, 404):
                    await self._block(provider, "dead", self.dead_block_s, error)
                    return None, None
                if error.retryable and attempt <= self.max_retries:
                    delay = self._backoff(attempt, error.retry_after)
                    # asked to wait longer than a backoff: retrying sooner only fails again (4 Dec: Groq said
                    # "try again in 37s" and was retried after 1, 2 and 4 s)
                    long = error.retry_after is not None and error.retry_after > self.backoff_max_s
                    if long:
                        delay = error.retry_after
                    if long or delay > most:
                        log.warning("%s asks to wait %.1fs (%s): switching to the next provider",
                                    provider.name, delay, type(error).__name__)
                        if isinstance(error, ProviderRateLimited):    # other calls skip it meanwhile
                            await self._block(provider, "minute", delay, error)
                        return None, delay
                    log.warning("%s failed (%s), retry %d in %.1fs", provider.name,
                                type(error).__name__, attempt, delay)
                    reason = "rate limit (Retry-After)" if error.retry_after is not None else "retry backoff"
                    # time.sleep would freeze the event loop; traced_wait = self._sleep + a 'wait' span
                    await traced_wait(self._sleep, delay, reason, provider=provider.name, purpose=call.purpose)
                    continue
                if error.retryable:                    # every retry failed: let the next calls skip it a while
                    await self._block(provider, "busy", self.busy_block_s, error)
                log.warning("%s gave up (%s), trying next provider", provider.name, type(error).__name__)
                return None, None
        return None, None

    async def _finished(self, call: "_Call", provider: ChatProvider, attempt: int, start: float,
                        response: ProviderResponse) -> LlmResult:
        """A successful answer: record its usage, return it as an LlmResult."""
        latency = time.perf_counter() - start
        billed_output = response.output_tokens + response.thinking_tokens
        cost = provider.cost(response.input_tokens, billed_output)
        cached = getattr(response, "cached_tokens", 0) or 0
        note = None
        if cached:
            # llm_calls has no column for it (yet): the count goes in the note, as "cached_tokens=N", and the log
            note = f"{CACHED_NOTE}{cached}"
            log.info("%s on %s: %d of %d input tokens served from the provider's prompt cache",
                     call.purpose, provider.name, cached, response.input_tokens)
        await self._record(call.purpose, provider, attempt, start, call.run_id, response=response, cost=cost,
                           messages=call.messages, note=note)
        self._spent(provider, response.input_tokens + billed_output, cost)
        return LlmResult(
            text=response.text, provider=provider.name, model=provider.model,
            finish_reason=response.finish_reason, input_tokens=response.input_tokens,
            output_tokens=response.output_tokens, thinking_tokens=response.thinking_tokens,
            latency_s=round(latency, 3), cost_usd=cost, attempts=call.attempts,
        )

    async def _record_estimate(self, call: "_Call", provider: ChatProvider, attempt: int, start: float,
                               written: str) -> None:
        """A stream that stopped before the provider's token count arrived: estimate (~4 characters per
        token) and record it as used, so leaving mid-answer is not a way around the daily budget."""
        prompt = sum(len(str(m.get("content", ""))) for m in call.messages)
        estimate = ProviderResponse(text=written, finish_reason="stopped",
                                    input_tokens=prompt // 4, output_tokens=len(written) // 4, thinking_tokens=0)
        cost = provider.cost(estimate.input_tokens, estimate.output_tokens)
        await self._record(call.purpose, provider, attempt, start, call.run_id, response=estimate,
                           cost=cost, note="stream stopped early; tokens estimated")
        self._spent(provider, estimate.input_tokens + estimate.output_tokens, cost)

    def _spent(self, provider: ChatProvider, tokens: int, cost: float | None) -> None:
        """Count a finished call in this process's view of today's budget (llm_calls has it too)."""
        if self.budget is not None:
            self.budget.spent(provider.name, current_user_id(), tokens, cost)

    # ---------- validated JSON ----------

    async def complete_structured(self, messages: list[dict], schema: type[T], *, purpose: str,
                                  max_tokens: int = 4000, temperature: float | None = 0,
                                  max_validation_retries: int = 2,
                                  run_id: int | None = None) -> tuple[T, LlmResult]:
        """Return (validated object, LlmResult of the successful call)."""
        conversation = _with_schema_instruction(messages, schema)
        last_error = ""
        for _ in range(max_validation_retries + 1):
            result = await self.complete(conversation, purpose=purpose, max_tokens=max_tokens,
                                         temperature=temperature, json_mode=True, run_id=run_id)
            try:
                return schema.model_validate_json(extract_json(result.text)), result
            except ValidationError as e:
                last_error = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'json'}: {err['msg']}"
                                       for err in e.errors()[:6])
                log.warning("invalid structured output for %s: %s", purpose, last_error)
                conversation = conversation + [
                    {"role": "assistant", "content": result.text},
                    {"role": "user", "content": f"That JSON was invalid: {last_error}. "
                                                "Reply again with corrected JSON only."},
                ]
        raise StructuredOutputError(f"{purpose}: output never matched {schema.__name__}: {last_error}")

    # ---------- helpers ----------

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_after <= self.backoff_max_s:
            return retry_after
        exponential = self.backoff_base_s * (2 ** (attempt - 1))         # 1s, 2s, 4s ...
        return min(exponential + random.uniform(0, self.backoff_base_s), self.backoff_max_s)

    async def _record(self, purpose, provider, attempt, start, run_id, *, response=None, cost=None,
                      error: ProviderError | None = None, note: str | None = None, messages=None):
        if self.usage_sink is None:
            return
        traced = purpose in self.trace_purposes and messages is not None and response is not None
        record = LlmCallRecord(
            purpose=purpose, provider=provider.name, model=provider.model,
            status="error" if error else "ok", attempt=attempt, run_id=run_id, user_id=current_user_id(),
            latency_ms=int((time.perf_counter() - start) * 1000),
            input_tokens=response.input_tokens if response else 0,
            output_tokens=response.output_tokens if response else 0,
            thinking_tokens=response.thinking_tokens if response else 0,
            cost_usd=cost, error=str(error)[:500] if error else note,
            prompt=self._cut(render_messages(messages)) if traced else None,
            response=self._cut(response.text) if traced else None,
        )
        try:
            await self.usage_sink(record)
        except Exception:   # logging usage must never break the actual LLM call
            log.exception("failed to record LLM usage")


    def _cut(self, text: str) -> str:
        """Keep traces readable and small: the start and the end of a very long text."""
        limit = self.trace_max_chars
        if len(text) <= limit:
            return text
        half = limit // 2
        return f"{text[:half]}\n\n[... {len(text) - limit:,} characters cut ...]\n\n{text[-half:]}"


def render_messages(messages: list[dict]) -> str:
    """A chat as plain text: '### system' / '### user' headers followed by each message."""
    return "\n\n".join(f"### {m.get('role', '?')}\n{m.get('content', '')}" for m in messages)


def cache_key(version: str, provider: str, model: str, messages: list[dict], schema: type[BaseModel]) -> str:
    """A fingerprint of one structured request exactly as complete_structured() would send it (the prompt with its
    schema instruction), plus the caller's prompt version and the model that would answer it. Two requests with the
    same key get the same question: a stored answer to the first may stand in for the second."""
    payload = json.dumps([version, provider, model, _with_schema_instruction(messages, schema)],
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_json(text: str) -> str:
    """Models sometimes wrap JSON in ```json fences or add a sentence; keep the {...} part."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


def _with_schema_instruction(messages: list[dict], schema: type[BaseModel]) -> list[dict]:
    """Tell the model the exact fields (a schema alone controls format, not meaning: P9 lesson)."""
    instruction = ("Reply with ONE JSON object only, no other text. It must match this JSON Schema "
                   "(field descriptions explain what each field means):\n"
                   + json.dumps(schema.model_json_schema()))
    messages = [dict(m) for m in messages]
    if messages and messages[0]["role"] == "system":
        messages[0]["content"] = f"{messages[0]['content']}\n\n{instruction}"
    else:
        messages.insert(0, {"role": "system", "content": instruction})
    return messages
