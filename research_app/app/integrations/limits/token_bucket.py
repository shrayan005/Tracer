"""A token bucket (rate limit step 1, 10 Dec 2026): `capacity` calls at once, then `rate` calls per second.

    tokens drip in at `rate` per second, never more than `capacity`; a call takes one (or `cost`) tokens,
    or waits until enough have dripped in. No timer: each check works out what dripped in since the last.

In memory, one bucket per process. rate_limiter.py runs the same logic inside Redis (one count for every process)
and falls back to this class while Redis is down.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

UNITS = {"s": 1, "sec": 1, "min": 60, "h": 3600, "hour": 3600}     # rate_limiter.parse_rate reads "30/min"


class TokenBucket:
    def __init__(self, rate: float, capacity: float, clock: Callable[[], float] = time.monotonic):
        if rate <= 0 or capacity <= 0:
            raise ValueError("rate and capacity must be positive")
        self.rate, self.capacity, self.clock = rate, capacity, clock
        self.tokens = capacity                   # starts full: the first burst goes at once
        self.updated = clock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def try_take(self, cost: float = 1) -> float:
        """Take `cost` tokens if they are there and return 0; else take nothing and return the seconds to wait."""
        if cost > self.capacity:
            raise ValueError(f"cost {cost} can never fit in a bucket of {self.capacity}")
        self._refill()
        if self.tokens >= cost:
            self.tokens -= cost
            return 0.0
        return (cost - self.tokens) / self.rate

    def try_take_up_to(self, want: int, least: int = 1) -> tuple[int, float]:
        """Take as many whole tokens as are there now, up to `want` (at least `least`): (taken, 0). Fewer than
        `least` there: (0, seconds until `least` are). For batches: send what fits now instead of waiting."""
        if least > self.capacity:
            raise ValueError(f"least {least} can never fit in a bucket of {self.capacity}")
        self._refill()
        if self.tokens >= least:
            taken = min(want, int(self.tokens))
            self.tokens -= taken
            return taken, 0.0
        return 0, (least - self.tokens) / self.rate

    async def take(self, cost: float = 1, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        """Wait until `cost` tokens are there, then take them (for outgoing calls)."""
        while (wait := self.try_take(cost)) > 0:
            await sleep(wait)
