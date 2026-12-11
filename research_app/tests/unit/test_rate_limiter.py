"""The app's one rate limiter (limits/rate_limiter.py) in memory with a fake clock, its Redis fallback, the source
hook on the shared HTTP client, and the settings' rate table. The Redis (Lua) version: tests/integration."""

import httpx
import pytest
from redis import asyncio as aioredis

from app.config import DEFAULT_RATE_LIMITS, Settings
from app.integrations.limits.http import SOURCE_HOSTS, source_rate_hook
from app.integrations.limits.rate_limiter import MemoryStore, Rate, RateLimiter, parse_rate, parse_rates, retry_after


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def limiter(table: dict[str, str], clock: FakeClock, store=None) -> RateLimiter:
    return RateLimiter(parse_rates(table), store or MemoryStore(clock=clock), sleep=clock.sleep,
                       fallback=MemoryStore(clock=clock))


def test_parse_rate_reads_count_unit_and_burst():
    assert parse_rate("30/min burst 10") == Rate(0.5, 10, "30/min burst 10")
    assert parse_rate("3/s") == Rate(3.0, 1, "3/s")                     # no burst: evenly spaced
    assert parse_rate("60/min burst 30").per_minute_at_most == 90       # full bucket + a minute of refill
    with pytest.raises(ValueError):
        parse_rate("0/min")


def test_off_removes_a_limit():
    assert set(parse_rates({"a": "1/s", "b": "off", "c": ""})) == {"a"}


async def test_try_acquire_allows_the_burst_then_returns_the_wait():
    clock = FakeClock()
    lim = limiter({"llm:groq": "30/min burst 2"}, clock)
    assert [await lim.try_acquire("llm:groq") for _ in range(2)] == [0.0, 0.0]
    assert await lim.try_acquire("llm:groq") == pytest.approx(2.0)      # one token every 2 s
    assert await lim.try_acquire("not:limited") == 0.0                  # a name with no rate is never limited


async def test_subjects_have_their_own_buckets_and_a_caller_can_bring_its_own_rate():
    clock = FakeClock()
    lim = limiter({}, clock)
    signup = Rate(2 / 3600, 2)
    for _ in range(2):
        assert await lim.try_acquire("signup", "1.1.1.1", rate=signup) == 0
    assert await lim.try_acquire("signup", "1.1.1.1", rate=signup) == pytest.approx(1800)
    assert await lim.try_acquire("signup", "2.2.2.2", rate=signup) == 0     # another IP


async def test_acquire_waits_its_turn_and_takes_a_cost_bigger_than_the_burst_in_parts():
    clock = FakeClock()
    lim = limiter({"src:ncbi": "3/s"}, clock)
    for _ in range(4):
        await lim.acquire("src:ncbi")
    assert clock.now == pytest.approx(1.0)                              # 1 at once, then one every 1/3 s
    lim = limiter({"embed:gemini": "60/min burst 30"}, clock := FakeClock())
    await lim.acquire("embed:gemini", cost=50)                          # 30 now, 20 more at 1 a second
    assert clock.now == pytest.approx(20.0)


async def test_acquire_up_to_takes_what_is_there():
    clock = FakeClock()
    lim = limiter({"embed:gemini": "90/min burst 90"}, clock)
    assert await lim.acquire_up_to("embed:gemini", 1) == 1
    assert await lim.acquire_up_to("embed:gemini", 100) == 89           # what is left, without waiting
    assert clock.now == 0


class BrokenStore:
    async def take(self, *args):
        raise aioredis.ConnectionError("redis down")


async def test_redis_down_falls_back_to_this_process_memory():
    clock = FakeClock()
    lim = limiter({"llm:groq": "30/min burst 1"}, clock, store=BrokenStore())
    assert await lim.try_acquire("llm:groq") == 0                       # still limited, never broken
    assert await lim.try_acquire("llm:groq") == pytest.approx(2.0)


def test_retry_after_is_whole_seconds_and_never_zero():
    assert retry_after(0.2) == 1 and retry_after(1799.1) == 1800


async def test_the_source_hook_limits_known_hosts_only():
    clock = FakeClock()
    lim = limiter({"src:arxiv": "20/min"}, clock)
    seen = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200)),
                               event_hooks={"request": [source_rate_hook(lim)]})
    for _ in range(3):
        await client.get("https://export.arxiv.org/api/query")
    assert clock.now == pytest.approx(6.0)                              # 3 s apart, as arXiv asks
    await client.get("https://some-publisher.example/paper.pdf")        # not a source: no wait
    assert clock.now == pytest.approx(6.0) and len(seen) == 4


def test_every_source_host_has_a_default_rate():
    assert set(SOURCE_HOSTS.values()) <= set(DEFAULT_RATE_LIMITS)


def test_the_rate_table_merges_overrides_and_picks_ncbis_keyed_rate():
    base = dict(database_url="postgresql+psycopg://x/y", _env_file=None)
    plain = Settings(**base).rate_table()
    assert plain["src:ncbi"] == "3/s burst 1" and "src:ncbi_keyed" not in plain
    keyed = Settings(**base, ncbi_api_key="k").rate_table()
    assert keyed["src:ncbi"] == DEFAULT_RATE_LIMITS["src:ncbi_keyed"]
    custom = Settings(**base, rate_limits={"llm:gemini": "10/min", "src:core": "off"}).rate_table()
    assert custom["llm:gemini"] == "10/min" and custom["llm:groq"] == DEFAULT_RATE_LIMITS["llm:groq"]
    assert "src:core" not in parse_rates(custom)
