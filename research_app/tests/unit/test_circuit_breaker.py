"""Unit tests for the LLM circuit breaker (5 Dec 2026): 429 classification, ProviderHealth, the gateway's skip /
block rules, and the user-facing messages. No network, no real Redis (a tiny in-memory fake)."""

import json
import time
from types import SimpleNamespace

import httpx
import openai
import pytest
import redis.asyncio as aioredis

from app.domain.errors import (AllProvidersBusy, AllProvidersFailed, ProviderRateLimited, ProviderRejected,
                               ProviderUnavailable)
from app.integrations.llm.gateway import LlmGateway
from app.integrations.llm.health import KEY, ProviderHealth, fingerprint
from app.integrations.llm.providers import rate_limit_kind, translate, wait_from_text
from tests.fakes import FakeProvider

MSG = [{"role": "user", "content": "hi"}]

# ---------- real provider messages (from the llm_calls table) ----------

GROQ_MINUTE = ("[groq] Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` "
               "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 5009, Requested 7788. "
               "Please try again in 35.9775s. Need more tokens?")
GROQ_DAY = ("[groq] Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` "
            "service tier `on_demand` on tokens per day (TPD): Limit 200000, Used 199613, Requested 2340. "
            "Please try again in 14m3.695999999s. Need more tokens?")
GROQ_TOO_BIG = ("[groq] Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` "
                "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 100, Requested 9100. "
                "Please try again in 9s")


def gemini_body(quota_id: str) -> list:
    return [{"error": {
        "code": 429,
        "message": "You exceeded your current quota, please check your plan and billing details. "
                   "Please retry in 41.6s.",
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
             "violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                             "quotaId": quota_id}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"},
        ]}}]


GEMINI_DAY_BODY = gemini_body("GenerateRequestsPerDayPerProjectPerModel-FreeTier")
GEMINI_MINUTE_BODY = gemini_body("GenerateRequestsPerMinutePerProjectPerModel-FreeTier")


def rate_limit_error(message: str, body=None, headers=None) -> openai.RateLimitError:
    response = httpx.Response(429, headers=headers or {}, request=httpx.Request("POST", "https://x"))
    return openai.RateLimitError(message, response=response, body=body)


def status_error(cls, status: int, message: str):
    response = httpx.Response(status, request=httpx.Request("POST", "https://x"))
    return cls(message, response=response, body=None)


# ---------- fakes ----------

class FakeClock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeRedis:
    """get / set(ex=) / delete, with expiry on the same clock as the ProviderHealth using it."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.data: dict[str, tuple[str, float | None]] = {}
        self.ex: dict[str, int] = {}

    async def get(self, key):
        value = self.data.get(key)
        if value is None:
            return None
        raw, expires = value
        if expires is not None and self.clock() >= expires:
            del self.data[key]
            return None
        return raw.encode()                      # real Redis returns bytes

    async def set(self, key, value, ex=None):
        self.data[key] = (value, None if ex is None else self.clock() + ex)
        self.ex[key] = ex

    async def delete(self, key):
        self.data.pop(key, None)


class BrokenRedis:
    async def get(self, key):
        raise aioredis.ConnectionError("redis down")

    async def set(self, key, value, ex=None):
        raise aioredis.ConnectionError("redis down")

    async def delete(self, key):
        raise aioredis.ConnectionError("redis down")


def real_provider(name="groq", model="openai/gpt-oss-120b", api_key="key-1"):
    """Shaped like OpenAICompatibleProvider for fingerprint(): name, model, config.api_key."""
    return SimpleNamespace(name=name, model=model, config=SimpleNamespace(api_key=api_key))


def breaker_gateway(*providers, health=None, **kwargs):
    records, sleeps = [], []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    async def sink(record):
        records.append(record)

    health = health if health is not None else ProviderHealth()        # memory only, real clock
    gateway = LlmGateway(list(providers), usage_sink=sink, max_retries=2, backoff_base_s=1.0, sleep=fake_sleep,
                         health=health, **kwargs)
    return gateway, health, records, sleeps


# ========== 1. classification + wait parsing ==========

@pytest.mark.parametrize("text, kind", [
    (GROQ_MINUTE, "minute"),
    (GROQ_DAY, "day"),
    (GROQ_TOO_BIG, "too_big"),
    (json.dumps(GEMINI_DAY_BODY), "day"),
    (json.dumps(GEMINI_MINUTE_BODY), "minute"),
    ("Error code: 429 - Too Many Requests", None),
    ("", None),
])
def test_rate_limit_kind(text, kind):
    assert rate_limit_kind(text) == kind


@pytest.mark.parametrize("text, seconds", [
    (GROQ_MINUTE, 35.9775),
    (GROQ_DAY, 14 * 60 + 3.695999999),
    (GROQ_TOO_BIG, 9.0),
    (json.dumps(GEMINI_DAY_BODY), 41.6),                       # "Please retry in 41.6s" comes first
    ('{"retryDelay": "41s"}', 41.0),
    ("Please try again in 1h2m3s", 3723.0),
    ("Error code: 429 - Too Many Requests", None),
    ("please try again later", None),
])
def test_wait_from_text(text, seconds):
    if seconds is None:
        assert wait_from_text(text) is None
    else:
        assert wait_from_text(text) == pytest.approx(seconds)


def test_wait_from_text_reads_milliseconds():
    # Groq formats waits as Go durations: a sub-second wait is written "520ms"
    assert wait_from_text("on requests per minute (RPM): Limit 30, Used 30, Requested 1. "
                          "Please try again in 520ms.") == pytest.approx(0.52)


# ========== 2. translate() ==========

def test_translate_keeps_the_gemini_body_and_sets_limit_and_wait():
    error = translate("gemini", rate_limit_error("Error code: 429", body=GEMINI_DAY_BODY))
    assert isinstance(error, ProviderRateLimited) and error.status == 429 and error.retryable
    assert error.limit == "day"
    assert error.retry_after == pytest.approx(41.6)
    assert "PerDay" in str(error) and "(day limit)" in str(error)       # the body detail survived


def test_translate_gemini_per_minute():
    error = translate("gemini", rate_limit_error("Error code: 429", body=GEMINI_MINUTE_BODY))
    assert error.limit == "minute" and error.retry_after == pytest.approx(41.6)


def test_translate_prefers_the_retry_after_header():
    error = translate("gemini", rate_limit_error("Error code: 429", body=GEMINI_MINUTE_BODY,
                                                 headers={"retry-after": "12"}))
    assert error.retry_after == 12.0 and error.limit == "minute"


def test_translate_groq_message_without_body():
    error = translate("groq", rate_limit_error(GROQ_DAY))
    assert error.limit == "day" and error.retry_after == pytest.approx(843.696, abs=0.01)
    assert translate("groq", rate_limit_error(GROQ_TOO_BIG)).limit == "too_big"


def test_translate_unknown_429_has_no_limit():
    error = translate("x", rate_limit_error("Error code: 429"))
    assert error.limit is None and error.retry_after is None and "(unknown limit)" in str(error)


def test_translate_404_and_503():
    rejected = translate("openrouter", status_error(openai.NotFoundError, 404, "No endpoints found for model"))
    assert isinstance(rejected, ProviderRejected) and rejected.status == 404
    unavailable = translate("groq", status_error(openai.InternalServerError, 503, "Service Unavailable"))
    assert isinstance(unavailable, ProviderUnavailable) and unavailable.status == 503


# ========== 3. ProviderHealth ==========

async def test_block_then_blocked_until_it_expires():
    clock = FakeClock()
    health = ProviderHealth(clock=clock)
    p = real_provider()
    assert await health.blocked(p) is None
    block = await health.block(p, "minute", 30, "slow down")
    assert block.kind == "minute" and block.left(clock()) == pytest.approx(30)
    clock.now += 29
    assert (await health.blocked(p)).kind == "minute"
    clock.now += 2
    assert await health.blocked(p) is None


async def test_a_longer_block_is_kept_and_a_shorter_one_is_replaced():
    clock = FakeClock()
    health = ProviderHealth(clock=clock)
    p = real_provider()
    await health.block(p, "day", 3600, "daily quota")
    kept = await health.block(p, "minute", 30, "per minute")
    assert kept.kind == "day" and (await health.blocked(p)).kind == "day"
    other = real_provider(name="gemini")
    await health.block(other, "minute", 30, "per minute")
    await health.block(other, "dead", 6 * 3600, "404")
    assert (await health.blocked(other)).kind == "dead"


async def test_fingerprint_is_about_this_key_and_model():
    old = real_provider(api_key="key-1")
    new_key = real_provider(api_key="key-2")
    new_model = real_provider(model="llama-3.3-70b")
    prints = {fingerprint(old), fingerprint(new_key), fingerprint(new_model)}
    assert len(prints) == 3 and all(f.startswith("groq:") for f in prints)
    assert "key-1" not in fingerprint(old)                     # the key itself is never stored
    health = ProviderHealth(clock=FakeClock())
    await health.block(old, "dead", 3600, "401 bad key")
    assert await health.blocked(old) is not None
    assert await health.blocked(new_key) is None and await health.blocked(new_model) is None


async def test_blocks_are_shared_through_redis_between_api_and_worker():
    clock = FakeClock()
    redis = FakeRedis(clock)
    api, worker = ProviderHealth(redis, clock=clock), ProviderHealth(redis, clock=clock)
    p = real_provider()
    await api.block(p, "day", 600, "daily quota")
    key = KEY.format(fingerprint=fingerprint(p))
    assert key in redis.data and redis.ex[key] == 601
    seen = await worker.blocked(p)
    assert seen is not None and seen.kind == "day" and seen.left(clock()) == pytest.approx(600)
    clock.now += 601
    assert await worker.blocked(p) is None and await api.blocked(p) is None


async def test_clear_forgets_the_block_in_memory_and_redis():
    clock = FakeClock()
    redis = FakeRedis(clock)
    health = ProviderHealth(redis, clock=clock)
    p = real_provider()
    await health.block(p, "dead", 3600, "404")
    await health.clear(p)
    assert await health.blocked(p) is None and redis.data == {}


async def test_unblock_in_one_process_is_seen_by_another():
    clock = FakeClock()
    redis = FakeRedis(clock)
    cli, worker = ProviderHealth(redis, clock=clock), ProviderHealth(redis, clock=clock)
    p = real_provider()
    await cli.block(p, "dead", 6 * 3600, "404")
    assert await worker.blocked(p) is not None          # the worker skipped it once: now it is in its memory
    await cli.clear(p)                                  # `python -m app.cli llm unblock`
    assert await worker.blocked(p) is None


async def test_redis_errors_fall_back_to_memory():
    clock = FakeClock()
    health = ProviderHealth(BrokenRedis(), clock=clock)
    p = real_provider()
    assert await health.blocked(p) is None              # get fails: not blocked, no exception
    await health.block(p, "busy", 60, "503")            # set fails: kept in memory
    assert (await health.blocked(p)).kind == "busy"
    await health.clear(p)                               # delete fails: memory still cleared
    assert await health.blocked(p) is None


async def test_unreadable_redis_value_is_not_a_block():
    redis = FakeRedis()
    p = real_provider()
    await redis.set(KEY.format(fingerprint=fingerprint(p)), "not json")
    assert await ProviderHealth(redis).blocked(p) is None


async def test_status_rows():
    clock = FakeClock()
    health = ProviderHealth(clock=clock)
    groq, gemini = real_provider("groq"), real_provider("gemini", model="gemini-2.5-flash")
    await health.block(gemini, "day", 600, "Quota exceeded ... secret provider text")
    rows = await health.status([groq, gemini])
    assert rows[0] == {"provider": "groq", "model": "openai/gpt-oss-120b", "state": "ok", "kind": None,
                       "seconds_left": 0, "until": None, "message": "groq: ok"}
    assert rows[1] == {"provider": "gemini", "model": "gemini-2.5-flash", "state": "blocked", "kind": "day",
                       "seconds_left": 600,
                       "until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock.now + 600)),
                       "message": "gemini: daily limit reached, free again in about 10 min"}
    assert "secret" not in json.dumps(rows)              # the provider's error text is not shown


# ========== 4. the gateway with a circuit breaker ==========

async def test_daily_limit_blocks_without_retry_and_the_next_call_skips_it():
    a = FakeProvider("a", [translate("a", rate_limit_error(GROQ_DAY))])
    b = FakeProvider("b", ["from b", "from b again"])
    gw, health, records, sleeps = breaker_gateway(a, b, switch_after_s=5.0, max_wait_s=60.0)
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 1 and sleeps == []                   # no retry of a used-up daily quota
    block = await health.blocked(a)
    assert block.kind == "day" and block.left() == pytest.approx(843.7, abs=2)
    result = await gw.complete(MSG, purpose="t")
    assert result.provider == "b" and result.attempts == 1
    assert a.calls == 1 and sleeps == []                   # skipped: 0 attempts on a, no wait
    assert [r.provider for r in records] == ["a", "b", "b"]


async def test_daily_limit_without_a_named_reset_uses_day_block_s():
    a = FakeProvider("a", [translate("a", rate_limit_error("Error code: 429", body=GEMINI_DAY_BODY))])
    gw, health, _, _ = breaker_gateway(a, FakeProvider("b", ["ok"]), day_block_s=1234.0)
    await gw.complete(MSG, purpose="t")
    assert (await health.blocked(a)).left() == pytest.approx(1234, abs=2)    # 41.6 s is not a daily reset


async def test_too_big_goes_to_the_next_provider_without_block_or_retry():
    a = FakeProvider("a", [translate("a", rate_limit_error(GROQ_TOO_BIG))])
    b = FakeProvider("b", ["from b"])
    gw, health, _, sleeps = breaker_gateway(a, b)
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 1 and sleeps == [] and await health.blocked(a) is None


async def test_404_blocks_dead_and_is_skipped_next_time():
    a = FakeProvider("a", [ProviderRejected("a", "No endpoints found", status=404)])
    b = FakeProvider("b", ["one", "two"])
    gw, health, _, sleeps = breaker_gateway(a, b, dead_block_s=7200.0)
    await gw.complete(MSG, purpose="t")
    block = await health.blocked(a)
    assert block.kind == "dead" and block.left() == pytest.approx(7200, abs=2)
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 1 and sleeps == []


async def test_400_is_not_blocked():
    a = FakeProvider("a", [ProviderRejected("a", "bad request", status=400)])
    gw, health, _, _ = breaker_gateway(a, FakeProvider("b", ["ok"]))
    await gw.complete(MSG, purpose="t")
    assert await health.blocked(a) is None


async def test_long_retry_after_switches_without_early_retries_and_blocks_minute():
    a = FakeProvider("a", [translate("a", rate_limit_error(GROQ_MINUTE))])     # "try again in 35.9775s"
    b = FakeProvider("b", ["from b", "from b again"])
    gw, health, _, sleeps = breaker_gateway(a, b)          # no switch_after_s, no max_wait_s: still switches
    assert gw.backoff_max_s < 35.9775
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 1 and sleeps == []                   # not retried after 1, 2, 4 s
    block = await health.blocked(a)
    assert block.kind == "minute" and block.left() == pytest.approx(36, abs=2)
    gw.switch_after_s = 5.0                                # next call: 36 s left > 5 s -> skip a
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 1 and sleeps == []


async def test_every_provider_blocked_too_long_raises_busy_at_once():
    a, b = FakeProvider("a", ["never"]), FakeProvider("b", ["never"])
    health = ProviderHealth()
    await health.block(a, "day", 3600, "daily quota")
    await health.block(b, "minute", 600, "per minute")
    gw, _, records, sleeps = breaker_gateway(a, b, health=health, switch_after_s=5.0, max_wait_s=30.0)
    with pytest.raises(AllProvidersBusy) as info:
        await gw.complete(MSG, purpose="t")
    busy = info.value
    assert isinstance(busy, AllProvidersFailed)            # old `except AllProvidersFailed` still catches it
    assert a.calls == 0 and b.calls == 0 and sleeps == [] and records == []
    assert "a: daily limit reached, free again in about 60 min" in busy.user_message
    assert "b: per-minute limit reached, free again in about 10 min" in busy.user_message
    assert busy.free_in == pytest.approx(600, abs=2)


async def test_only_dead_providers_have_no_free_in_and_failed_ones_are_named():
    a = FakeProvider("a", ["never"])
    b = FakeProvider("b", [ProviderRejected("b", "bad request", status=400)])
    health = ProviderHealth()
    await health.block(a, "dead", 6 * 3600, "401")
    gw, _, _, _ = breaker_gateway(a, b, health=health)
    with pytest.raises(AllProvidersBusy) as info:
        await gw.complete(MSG, purpose="t")
    assert info.value.free_in is None and a.calls == 0
    assert "a: not usable" in info.value.user_message and "b: failed" in info.value.user_message


async def test_a_short_block_is_waited_out_instead_of_skipped():
    a, b = FakeProvider("a", ["from a"]), FakeProvider("b", ["from b"])
    health = ProviderHealth()
    await health.block(a, "minute", 3, "per minute")
    gw, _, _, sleeps = breaker_gateway(a, b, health=health, switch_after_s=5.0, max_wait_s=60.0)
    assert (await gw.complete(MSG, purpose="t")).provider == "a"
    assert sleeps == [pytest.approx(3, abs=0.5)] and b.calls == 0


async def test_a_short_daily_block_is_not_waited_out():
    a, b = FakeProvider("a", ["from a"]), FakeProvider("b", ["from b"])
    health = ProviderHealth()
    await health.block(a, "day", 3, "daily")
    gw, _, _, sleeps = breaker_gateway(a, b, health=health, switch_after_s=5.0, max_wait_s=60.0)
    assert (await gw.complete(MSG, purpose="t")).provider == "b" and sleeps == [] and a.calls == 0


async def test_a_long_minute_block_is_the_last_resort_within_max_wait():
    a = FakeProvider("a", ["from a"])
    b = FakeProvider("b", [ProviderRejected("b", "bad request", status=400)])
    health = ProviderHealth()
    await health.block(a, "minute", 20, "per minute")
    gw, _, _, sleeps = breaker_gateway(a, b, health=health, switch_after_s=5.0, max_wait_s=60.0)
    assert (await gw.complete(MSG, purpose="t")).text == "from a"       # skipped first, waited for at the end
    assert b.calls == 1 and sleeps == [pytest.approx(20, abs=1)]


async def test_retries_exhausted_on_503_blocks_busy():
    a = FakeProvider("a", [ProviderUnavailable("a", "503", status=503)] * 3)
    b = FakeProvider("b", ["from b", "from b again"])
    gw, health, _, sleeps = breaker_gateway(a, b, switch_after_s=5.0, max_wait_s=60.0, busy_block_s=60.0)
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 3 and len(sleeps) == 2               # normal retries first
    block = await health.blocked(a)
    assert block.kind == "busy" and block.left() == pytest.approx(60, abs=2)
    assert (await gw.complete(MSG, purpose="t")).provider == "b"
    assert a.calls == 3 and len(sleeps) == 2               # skipped the next time


async def test_stream_skips_a_blocked_provider_too():
    a, b = FakeProvider("a", ["never"]), FakeProvider("b", ["from b"])
    health = ProviderHealth()
    await health.block(a, "dead", 3600, "404")
    gw, _, _, _ = breaker_gateway(a, b, health=health)
    pieces = [item async for item in gw.stream(MSG, purpose="chat") if isinstance(item, str)]
    assert "".join(pieces) == "from b" and a.calls == 0


async def test_a_broken_health_store_never_breaks_a_call():
    class ExplodingHealth:
        async def blocked(self, provider):
            raise RuntimeError("boom")

        async def block(self, *args):
            raise RuntimeError("boom")

    a = FakeProvider("a", [ProviderRejected("a", "gone", status=404)])
    b = FakeProvider("b", ["from b"])
    gw, _, _, _ = breaker_gateway(a, b, health=ExplodingHealth())
    assert (await gw.complete(MSG, purpose="t")).provider == "b"


async def test_without_health_nothing_is_remembered_between_calls():
    # health=None: the old behaviour (every call starts from zero); a daily limit is still not retried
    day = translate("a", rate_limit_error(GROQ_DAY))
    a = FakeProvider("a", [day, day])
    b = FakeProvider("b", ["one", "two"])
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
    gw = LlmGateway([a, b], max_retries=2, sleep=fake_sleep)
    assert gw.health is None
    await gw.complete(MSG, purpose="t")
    await gw.complete(MSG, purpose="t")
    assert a.calls == 2 and sleeps == []
    gw2 = LlmGateway([FakeProvider("a", [ProviderRejected("a", "x", 404)])], sleep=fake_sleep)
    with pytest.raises(AllProvidersFailed) as info:
        await gw2.complete(MSG, purpose="t")
    assert not isinstance(info.value, AllProvidersBusy)


# ========== 5. user-facing messages ==========

def busy_error() -> AllProvidersBusy:
    return AllProvidersBusy([ProviderRateLimited("groq", "raw provider text")],
                            "The AI providers are at their limits right now. groq: daily limit reached, "
                            "free again in about 14 min.", free_in=840)


def test_job_user_message_shows_the_busy_message():
    from app.services.job_service import LLM_BUSY, user_message
    error = busy_error()
    assert user_message(error, 7) == error.user_message
    assert "raw provider text" not in user_message(error, 7)
    assert user_message(AllProvidersFailed([]), 7) == LLM_BUSY


def test_draft_friendly_shows_the_busy_message():
    from app.services.draft_service import friendly
    error = busy_error()
    assert friendly(error, "outline") == error.user_message
    revised = friendly(error, "revise")
    assert revised.startswith(f"could not revise the section: {error.user_message}")


# ========== 6. HealthService.providers() ==========

async def test_health_service_providers_with_a_breaker():
    from app.services.health_service import HealthService
    a, b = FakeProvider("a", []), FakeProvider("b", [])
    health = ProviderHealth()
    await health.block(a, "day", 3600, "daily quota")
    gw = LlmGateway([a, b], health=health)
    service = HealthService(None, None, gw)
    rows = await service.providers()
    assert [(r.provider, r.state, r.kind) for r in rows] == [("a", "blocked", "day"), ("b", "ok", None)]
    assert rows[0].seconds_left == pytest.approx(3600, abs=2) and rows[0].until.endswith("Z")
    llm = await service._llm(deep=False)
    assert llm.ok and "blocked: a: daily limit reached" in llm.detail      # one of two still works


async def test_health_service_llm_is_down_when_every_provider_is_blocked():
    from app.services.health_service import HealthService
    a = FakeProvider("a", [])
    health = ProviderHealth()
    await health.block(a, "dead", 3600, "401")
    llm = await HealthService(None, None, LlmGateway([a], health=health))._llm(deep=False)
    assert not llm.ok


async def test_health_service_providers_without_a_breaker():
    from app.services.health_service import HealthService
    gw = LlmGateway([FakeProvider("a", []), FakeProvider("b", [])])
    rows = await HealthService(None, None, gw).providers()
    assert [(r.provider, r.model, r.state, r.message) for r in rows] == [
        ("a", "a-model", "ok", "a: ok"), ("b", "b-model", "ok", "b: ok")]
