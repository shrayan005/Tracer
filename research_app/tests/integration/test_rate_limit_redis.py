"""The rate limiter's Redis store (10 Dec 2026), on the real Redis: the Lua script refills and takes as one step,
so many callers at once never take more than the bucket holds. Uses its own key names, deleted afterwards.
Run: python -m pytest -m integration tests/integration/test_rate_limit_redis.py"""

import asyncio

import pytest
from redis import asyncio as aioredis

from app.config import get_settings
from app.integrations.limits.rate_limiter import PREFIX, Rate, RateLimiter, RedisStore

pytestmark = pytest.mark.integration
NAME = "integration-test-bucket"


async def test_concurrent_callers_never_take_more_than_the_burst():
    redis = aioredis.Redis.from_url(get_settings().redis_url)
    try:
        await redis.delete(f"{PREFIX}{NAME}")
        limiter = RateLimiter({NAME: Rate(1 / 3600, 5, "1/h burst 5")}, RedisStore(redis))
        waits = await asyncio.gather(*(limiter.try_acquire(NAME) for _ in range(20)))
        assert sum(w == 0 for w in waits) == 5                     # exactly the burst, though 20 asked at once
        assert all(w > 3000 for w in waits if w)                   # the rest: ~an hour until the next token
        assert await redis.ttl(f"{PREFIX}{NAME}") > 0              # the bucket cleans itself up
    finally:
        await redis.delete(f"{PREFIX}{NAME}")
        await redis.aclose()


async def test_tokens_drip_back_on_redis_time():
    redis = aioredis.Redis.from_url(get_settings().redis_url)
    try:
        await redis.delete(f"{PREFIX}{NAME}")
        limiter = RateLimiter({NAME: Rate(20, 1, "20/s")}, RedisStore(redis))
        assert await limiter.try_acquire(NAME) == 0
        wait = await limiter.try_acquire(NAME)
        assert 0 < wait <= 0.05                                    # 1/20 s
        await asyncio.sleep(wait + 0.02)
        assert await limiter.try_acquire(NAME) == 0
    finally:
        await redis.delete(f"{PREFIX}{NAME}")
        await redis.aclose()
