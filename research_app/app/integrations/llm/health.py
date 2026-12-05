"""
Provider health: a circuit breaker for the LLM providers (5 Dec 2026).

The gateway used to start from zero on every call: Gemini said "daily quota used up", and the next call asked
Gemini again, retried it 3 times with waits, then Groq, ... (4 Dec: 209 failed Gemini attempts, 409 failed Groq
attempts, 13 calls to an OpenRouter model that no longer exists). Now a failure that waiting can't fix soon BLOCKS
the provider for a while, and every call skips a blocked provider at once (no attempt, no wait):

    kind      when                                               blocked for
    minute    a 429 asking for a longer wait than a call waits   the wait it asked for
    day       a 429 for a DAILY quota                            the wait it named, else day_block_s (then ONE
                                                                 call tries again: still used up -> blocked again)
    dead      401 / 403 / 404: bad key, unknown or removed model  dead_block_s
    busy      still failing after every retry (429 or 5xx)       busy_block_s

Blocks live in Redis with an expiry, so the API and the worker processes share them (whichever learns it first,
the other skips the provider too), and the expiry is the "try again" (half-open) step. Each block's key holds a
fingerprint of the provider's model and API key: a NEW key or model is never blocked by the old one's failures.
If Redis is down, blocks are kept in this process only: a breaker must never break the app.
"""

import hashlib
import json
import time
from dataclasses import asdict, dataclass

import redis.asyncio as aioredis

from app.common.logging import get_logger

log = get_logger(__name__)

KEY = "llm:block:{fingerprint}"
KINDS = ("minute", "day", "dead", "busy")


@dataclass
class Block:
    provider: str
    model: str
    kind: str              # minute | day | dead | busy
    reason: str            # the provider's error, shortened (logs, the CLI; not for users)
    until: float           # epoch seconds

    def left(self, now: float | None = None) -> float:
        return max(0.0, self.until - (time.time() if now is None else now))

    def describe(self, now: float | None = None) -> str:
        """For users: what is wrong and when it is free again (no provider error text)."""
        what = {"minute": "per-minute limit reached", "day": "daily limit reached",
                "dead": "not usable (API key or model rejected)", "busy": "not answering"}[self.kind]
        return f"{self.provider}: {what}, {when(self.left(now))}"


def when(seconds: float) -> str:
    if seconds < 90:
        return f"free again in about {max(1, round(seconds))} s"
    if seconds < 3 * 3600:
        return f"free again in about {round(seconds / 60)} min"
    return f"blocked until about {time.strftime('%H:%M UTC', time.gmtime(time.time() + seconds))}"


def fingerprint(provider) -> str:
    """name + model + a hash of the API key: a block is about THIS key and model."""
    config = getattr(provider, "config", None)
    secret = getattr(config, "api_key", "") or ""
    digest = hashlib.sha256(f"{provider.model}\0{secret}".encode()).hexdigest()[:12]
    return f"{provider.name}:{digest}"


class ProviderHealth:
    def __init__(self, redis: aioredis.Redis | None = None, clock=time.time):
        self.redis = redis
        self.clock = clock
        self._memory: dict[str, Block] = {}        # this process's copy (and the only one when Redis is down)

    async def blocked(self, provider) -> Block | None:
        """The provider's block if it is blocked now, else None. Redis is the truth when it answers (one GET,
        well under a millisecond), so an unblock from another process (`cli llm unblock`) counts at once; this
        process's memory is only the fallback for when Redis is down."""
        key = fingerprint(provider)
        now = self.clock()
        if self.redis is not None:
            try:
                raw = await self.redis.get(KEY.format(fingerprint=key))
            except aioredis.RedisError as e:
                log.warning("provider health: Redis unavailable (get): %s", e)
            else:
                block = None
                if raw:
                    try:
                        block = Block(**json.loads(raw))
                    except (TypeError, ValueError):
                        block = None
                if block is not None and block.left(now) > 0:
                    self._memory[key] = block
                    return block
                self._memory.pop(key, None)
                return None
        block = self._memory.get(key)
        if block is not None and block.left(now) <= 0:
            del self._memory[key]
            block = None
        return block

    async def block(self, provider, kind: str, seconds: float, reason: str) -> Block:
        """Block the provider for `seconds` (a longer block already there is kept)."""
        key = fingerprint(provider)
        until = self.clock() + max(1.0, seconds)
        current = await self.blocked(provider)
        if current is not None and current.until >= until:
            return current
        new = Block(provider=provider.name, model=provider.model, kind=kind, reason=reason[:300], until=until)
        self._memory[key] = new
        log.warning("LLM provider %s blocked for %.0f s (%s limit): %s", provider.name, seconds, kind, reason[:200])
        if self.redis is not None:
            try:
                await self.redis.set(KEY.format(fingerprint=key), json.dumps(asdict(new)), ex=max(1, int(seconds + 1)))
            except aioredis.RedisError as e:
                log.warning("provider health: Redis unavailable (set): %s", e)
        return new

    async def clear(self, provider) -> None:
        """Forget a block (the CLI's `llm unblock`, or after a provider answered again)."""
        key = fingerprint(provider)
        self._memory.pop(key, None)
        if self.redis is not None:
            try:
                await self.redis.delete(KEY.format(fingerprint=key))
            except aioredis.RedisError as e:
                log.warning("provider health: Redis unavailable (delete): %s", e)

    async def status(self, providers) -> list[dict]:
        """Each provider: ok, or blocked (kind, seconds left, until, a user-safe line)."""
        out = []
        for p in providers:
            block = await self.blocked(p)
            row = {"provider": p.name, "model": p.model, "state": "ok", "kind": None, "seconds_left": 0,
                   "until": None, "message": f"{p.name}: ok"}
            if block is not None:
                left = block.left(self.clock())
                row.update(state="blocked", kind=block.kind, seconds_left=round(left),
                           until=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(block.until)),
                           message=block.describe(self.clock()))
            out.append(row)
        return out
