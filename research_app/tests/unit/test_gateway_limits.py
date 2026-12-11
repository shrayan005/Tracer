"""The gateway with the app's rate limits and daily budgets (10 Dec 2026): a short wait for a token, a long one
switches provider, budgets checked before every call stop a running job, a spent provider is skipped."""

import pytest

from app.domain.errors import BudgetExceededError
from app.integrations.limits.budget import DailyBudget, DaySpend
from app.integrations.limits.rate_limiter import MemoryStore, RateLimiter, parse_rates
from app.integrations.llm.gateway import LlmGateway
from app.integrations.llm.run_context import user_scope
from tests.fakes import FakeProvider

MSG = [{"role": "user", "content": "hi"}]


class FakeClock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(round(seconds, 2))
        self.now += seconds


def gateway(*providers, rates=None, budget=None, switch_after_s=None, max_wait_s=None):
    clock = FakeClock()
    limiter = RateLimiter(parse_rates(rates or {}), MemoryStore(clock=clock), sleep=clock.sleep) if rates else None
    gw = LlmGateway(list(providers), sleep=clock.sleep, limiter=limiter, budget=budget,
                    switch_after_s=switch_after_s, max_wait_s=max_wait_s)
    return gw, clock


def day_budget(spend: DaySpend, **limits) -> DailyBudget:
    async def source(_since):
        return spend
    return DailyBudget(source, cache_s=1e9, **limits)


async def test_calls_wait_their_turn_for_the_providers_rate():
    a = FakeProvider("a", ["1", "2", "3"])
    gw, clock = gateway(a, rates={"llm:a": "30/min burst 1"})
    for _ in range(3):
        await gw.complete(MSG, purpose="t")
    assert clock.sleeps == [2.0, 2.0]                           # one token every 2 s


async def test_a_long_rate_wait_tries_the_next_provider_first():
    a, b = FakeProvider("a", ["a1", "a2"]), FakeProvider("b", ["b1"])
    gw, clock = gateway(a, b, rates={"llm:a": "1/min burst 1"}, switch_after_s=5)
    assert (await gw.complete(MSG, purpose="t")).provider == "a"
    assert (await gw.complete(MSG, purpose="t")).provider == "b"   # a's next token is 60 s away: b now
    assert clock.sleeps == []


async def test_the_days_token_budget_stops_a_running_job_before_the_call():
    a = FakeProvider("a", ["ok"])
    spend = DaySpend()
    gw, _ = gateway(a, budget=day_budget(spend, user_tokens=1000))
    with user_scope(7):
        await gw.complete(MSG, purpose="t")
        spend.user_tokens[7] = 1000
        with pytest.raises(BudgetExceededError, match="your daily LLM budget"):
            await gw.complete(MSG, purpose="t")
    assert a.calls == 1                                          # nothing sent once it ran out


async def test_a_provider_whose_dollars_are_spent_is_skipped_and_none_left_stops():
    paid, free = FakeProvider("gemini", ["g"]), FakeProvider("groq", ["q1"])
    spend = DaySpend(provider_usd={"gemini": 2.0})
    gw, _ = gateway(paid, free, budget=day_budget(spend, provider_usd={"gemini": 1.0}))
    assert (await gw.complete(MSG, purpose="t")).provider == "groq"
    assert paid.calls == 0
    only_paid, _ = gateway(FakeProvider("gemini", ["g"]), budget=day_budget(spend, provider_usd={"gemini": 1.0}))
    with pytest.raises(BudgetExceededError, match=r"gemini's daily budget \(\$1.00\)"):
        await only_paid.complete(MSG, purpose="t")


async def test_each_answer_counts_in_the_budget_at_once():
    spend = DaySpend()
    b = day_budget(spend, provider_usd={"a": 1.0})
    gw, _ = gateway(FakeProvider("a", ["x"]), budget=b)
    with user_scope(3):
        await gw.complete(MSG, purpose="t")
    assert spend.user_tokens == {3: 17} and spend.chat_tokens == 17   # 10 in + 5 out + 2 thinking
    assert spend.provider_usd["a"] == pytest.approx(17 / 1e6)
