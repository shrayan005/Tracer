"""Daily budgets (limits/budget.py): tokens for everyone and per user, dollars per provider, read from llm_calls
with a short cache. A fake spend source: no database."""

from datetime import datetime, timezone

import pytest

from app.domain.errors import BudgetExceededError
from app.integrations.limits.budget import DailyBudget, DaySpend


class Source:
    def __init__(self):
        self.spend, self.reads = DaySpend(), 0

    async def __call__(self, since):
        self.reads += 1
        copy = DaySpend(self.spend.chat_tokens, dict(self.spend.user_tokens), dict(self.spend.provider_usd))
        return copy


def budget(source, clock=None, now=None, **limits):
    return DailyBudget(source, clock=clock or (lambda: 0.0),
                       now=now or (lambda: datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)), **limits)


def test_rows_from_llm_calls_become_a_day_spend():
    spend = DaySpend.from_rows([(7, "groq", False, 1000, 0.01), (7, "gemini", True, 500, 0.0001),
                                (None, "gemini", False, 200, 0.02)])
    assert spend.chat_tokens == 1200                         # embeddings stay out of the token budgets
    assert spend.user_tokens == {7: 1000}
    assert spend.provider_usd == {"groq": 0.01, "gemini": pytest.approx(0.0201)}   # ... but count in dollars


async def test_the_global_and_the_users_token_budgets_stop_work():
    source = Source()
    b = budget(source, global_tokens=10_000, user_tokens=3_000)
    await b.check(7)
    source.spend.user_tokens[7], source.spend.chat_tokens = 3_000, 3_000
    b._spend = None                                          # re-read now
    with pytest.raises(BudgetExceededError) as e:
        await b.check(7)
    assert "your daily LLM budget" in str(e.value) and e.value.retry_after == 2 * 3600 + 1   # to midnight UTC
    await b.check(8)                                         # another user is fine ...
    await b.check(None)                                      # ... and so is the CLI (no user)
    source.spend.chat_tokens = 10_000
    b._spend = None
    with pytest.raises(BudgetExceededError, match="shared daily"):
        await b.check(8)


async def test_a_providers_dollar_budget():
    source = Source()
    b = budget(source, provider_usd={"gemini": 1.0, "groq": 0})
    assert await b.provider_over("gemini") is None and await b.provider_over("groq") is None
    b.spent("gemini", 7, 1000, 1.0)                          # this process's call counts at once
    assert "gemini's daily budget ($1.00)" in await b.provider_over("gemini")
    with pytest.raises(BudgetExceededError):
        await b.check_provider("gemini")


async def test_spend_is_re_read_only_every_few_seconds_and_at_a_new_day():
    source, t = Source(), [0.0]
    day = [datetime(2026, 12, 10, 23, 59, 58, tzinfo=timezone.utc)]
    b = budget(source, clock=lambda: t[0], now=lambda: day[0], cache_s=5)
    for _ in range(10):
        await b.spend()
    assert source.reads == 1
    t[0] = 5
    await b.spend()
    assert source.reads == 2
    b.spent("groq", 1, 500, None)
    day[0] = datetime(2026, 12, 11, 0, 0, 1, tzinfo=timezone.utc)   # midnight: a fresh day at once
    assert (await b.spend()).chat_tokens == 0 and source.reads == 3


async def test_a_database_error_keeps_the_last_count_and_never_blocks():
    calls = []

    async def flaky(since):
        calls.append(since)
        if len(calls) > 1:
            raise RuntimeError("db down")
        return DaySpend(chat_tokens=5)
    b = budget(flaky, cache_s=0, global_tokens=100)
    assert (await b.spend()).chat_tokens == 5
    assert (await b.spend()).chat_tokens == 5                 # the error is logged, the old count kept
    await b.check(None)


async def test_the_summary_gives_each_budget_as_numbers_for_the_admin_page():
    source = Source()
    source.spend = DaySpend(chat_tokens=1_500, user_tokens={7: 1_500}, provider_usd={"gemini": 0.25, "groq": 0.01})
    rows = await budget(source, global_tokens=10_000, user_tokens=3_000, provider_usd={"gemini": 1.0}).summary()
    assert rows == [
        {"name": "chat tokens (all users)", "unit": "tokens", "used": 1_500, "limit": 10_000},
        {"name": "chat tokens (each user)", "unit": "tokens", "used": None, "limit": 3_000},
        {"name": "gemini dollars", "unit": "usd", "used": 0.25, "limit": 1.0},
        {"name": "groq dollars", "unit": "usd", "used": 0.01, "limit": None},     # spent, but no cap: "no limit"
    ]
