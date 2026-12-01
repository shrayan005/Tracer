"""
Where a quote sits in a PDF (the citation viewer), remembered in Redis: finding it again costs a child process and
a read of every page (~0.1-1 s), and the same citation is clicked again and again.

Key: the file's sha256 (the same bytes always give the same answer), a hash of quote + passage, and the locator
version (a better locator never serves an old answer). Nothing about the user is in it: the access check happens
BEFORE the cache is asked. A cache must never break the app: if Redis is down, it remembers nothing.
"""

import hashlib

import redis.asyncio as aioredis

from app.common.logging import get_logger

log = get_logger(__name__)

TTL_SECONDS = 30 * 24 * 3600


def locate_key(sha256: str, quote: str, passage: str, version: str) -> str:
    text_hash = hashlib.sha256(f"{quote}\x00{passage}".encode()).hexdigest()
    return f"pdf:locate:v{version}:{sha256}:{text_hash}"


class LocateCache:
    def __init__(self, redis: aioredis.Redis, ttl_seconds: int = TTL_SECONDS):
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def get(self, key: str) -> str | None:
        try:
            value = await self.redis.get(key)
        except aioredis.RedisError as e:
            log.warning("locate cache unavailable (get): %s", e)
            return None
        return value.decode() if isinstance(value, bytes) else value

    async def put(self, key: str, value: str) -> None:
        try:
            await self.redis.set(key, value, ex=self.ttl_seconds)
        except aioredis.RedisError as e:
            log.warning("locate cache unavailable (set): %s", e)
