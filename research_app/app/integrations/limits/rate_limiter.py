"""
Rate limits (10 Dec 2026): ONE kind for the whole app, a token bucket per name, shared by every process.

    name      what is limited: "llm:groq", "embed:gemini", "src:openalex", "signup" (+ a subject: the client IP)
    rate      "30/min burst 10": tokens drip in at 30 a minute; at most 10 wait in the bucket (calls at once)
    store     Redis (one bucket for the API and both workers; a Lua script does read-refill-take as ONE step,
              so two processes can never both take the last token), else this process's memory if Redis is
              down: less exact (each process counts alone), never broken

Outgoing calls WAIT their turn (acquire); incoming requests are refused with the wait (try_acquire -> 429).
A name with no rate is not limited. Budgets (how much per day) are a different thing: budget.py.
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from redis import asyncio as aioredis

from app.common.logging import get_logger
from app.common.tracing import wait as traced_wait
from app.integrations.limits.token_bucket import UNITS, TokenBucket

log = get_logger(__name__)
PREFIX = "rate:"


@dataclass(frozen=True)
class Rate:
    per_s: float                 # tokens dripping in per second
    burst: int                   # bucket size: calls allowed at once
    text: str = ""               # as written in the settings, for status output

    @property
    def per_minute_at_most(self) -> float:
        """The most calls any 60 seconds can see: a full bucket plus a minute of refill."""
        return self.burst + self.per_s * 60


def parse_rate(text: str) -> Rate:
    """'30/min burst 10' -> Rate(0.5/s, burst 10). Without 'burst' the burst is 1: calls evenly spaced."""
    spec, _, burst = text.partition("burst")
    count, unit = spec.split("/")
    per_s = float(count) / UNITS[unit.strip()]
    size = int(burst) if burst.strip() else 1
    if per_s <= 0 or size < 1:
        raise ValueError(f"bad rate {text!r}: need a positive count and burst >= 1")
    return Rate(per_s, size, text.strip())


def parse_rates(table: dict[str, str]) -> dict[str, Rate]:
    """The settings' table; 'off' (or empty) means no limit for that name."""
    return {name: parse_rate(text) for name, text in table.items() if text and text.strip().lower() != "off"}


class MemoryStore:
    """Buckets in this process's memory (tests, and the fallback while Redis is down)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.buckets: dict[str, TokenBucket] = {}

    async def take(self, key: str, rate: Rate, want: int, least: int) -> tuple[int, float]:
        bucket = self.buckets.get(key)
        if bucket is None or bucket.rate != rate.per_s or bucket.capacity != rate.burst:
            bucket = self.buckets[key] = TokenBucket(rate.per_s, rate.burst, clock=self.clock)
        return bucket.try_take_up_to(want, least)


# The same refill-and-take as TokenBucket, run INSIDE Redis: nothing else runs between its read and its write.
# Redis's own clock (TIME), so processes with slightly different clocks still agree. Returns {taken, wait}
# (wait as a string: Redis turns Lua numbers into integers on the way out).
TAKE_LUA = """
local rate, cap = tonumber(ARGV[1]), tonumber(ARGV[2])
local want, least = tonumber(ARGV[3]), tonumber(ARGV[4])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local saved = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(saved[1]) or cap
local at = tonumber(saved[2]) or now
tokens = math.min(cap, tokens + math.max(0, now - at) * rate)
local taken, wait = 0, 0
if tokens >= least then
  taken = math.min(want, math.floor(tokens))
else
  wait = (least - tokens) / rate
end
tokens = tokens - taken
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'at', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 60)
return {taken, tostring(wait)}
"""


class RedisStore:
    """Buckets in Redis: one per name (+ subject), shared by every process."""

    def __init__(self, redis: aioredis.Redis):
        self.script = redis.register_script(TAKE_LUA)

    async def take(self, key: str, rate: Rate, want: int, least: int) -> tuple[int, float]:
        taken, wait = await self.script(keys=[key], args=[rate.per_s, rate.burst, want, least])
        return int(taken), float(wait)


class RateLimiter:
    def __init__(self, rates: dict[str, Rate], store: RedisStore | MemoryStore | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 fallback: MemoryStore | None = None):
        self.rates = rates
        self.store = store or MemoryStore()
        self.fallback = fallback or MemoryStore()   # used only while the store (Redis) fails
        self._sleep = sleep
        self._warned_at = 0.0

    def rate(self, name: str) -> Rate | None:
        return self.rates.get(name)

    async def try_acquire(self, name: str, subject: str = "", rate: Rate | None = None) -> float:
        """Take one token now: 0.0. None there: take nothing, return the seconds until one is (-> a 429).
        `rate`: a rate this caller defines itself (sign-up limits come from their own settings)."""
        rate = rate or self.rates.get(name)
        if rate is None:
            return 0.0
        _, wait = await self._take(name, subject, rate, 1, 1)
        return wait

    async def acquire_up_to(self, name: str, want: int, subject: str = "",
                            on_wait: Callable[[float], Awaitable[None]] | None = None) -> int:
        """Wait until at least one token is there, then take as many as are, up to `want`; returns how many.
        For batches (embedding texts): send what fits now instead of waiting for room for the whole batch."""
        rate = self.rates.get(name)
        if rate is None or want <= 0:
            return want
        while True:
            taken, wait = await self._take(name, subject, rate, want, 1)
            if taken:
                return taken
            if on_wait is not None:
                await on_wait(wait)
            await traced_wait(self._sleep, wait, f"rate limit {name}", limit=rate.text)

    async def acquire(self, name: str, cost: int = 1, subject: str = "") -> None:
        """Wait until `cost` tokens have been taken (outgoing calls). A cost bigger than the burst is taken
        in parts, as they drip in."""
        left = cost
        while left > 0:
            left -= await self.acquire_up_to(name, left, subject)

    async def _take(self, name: str, subject: str, rate: Rate, want: int, least: int) -> tuple[int, float]:
        key = f"{PREFIX}{name}:{subject}" if subject else f"{PREFIX}{name}"
        least = min(least, rate.burst)
        try:
            return await self.store.take(key, rate, want, least)
        except (aioredis.RedisError, OSError) as e:          # Redis down: count in this process meanwhile
            now = time.monotonic()
            if now - self._warned_at > 60:                   # once a minute, not once per call
                log.warning("rate limits: Redis unavailable (%s): counting in this process only", e)
                self._warned_at = now
            return await self.fallback.take(key, rate, want, least)


def retry_after(wait: float) -> int:
    """A wait as whole seconds for a Retry-After header (never 0: 'now' would just be refused again)."""
    return max(1, math.ceil(wait))
