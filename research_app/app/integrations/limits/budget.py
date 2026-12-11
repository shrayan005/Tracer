"""
Daily budgets (10 Dec 2026): how MUCH may be spent per UTC day. Rates (rate_limiter.py) only say how FAST.

    global    chat tokens of every user together (GLOBAL_DAILY_TOKEN_BUDGET)
    user      chat tokens of one user (DAILY_TOKEN_BUDGET)
    provider  US dollars on one provider, chat + embeddings (LLM_DAILY_USD_BUDGETS: paid keys, e.g. gemini)

Checked before EVERY call (the gateway, the embedder), so a budget that runs out stops running jobs too, not only
new ones. Counted from llm_calls, the record every call already writes (every process, CLI and evals included):
one GROUP BY query, re-read at most every few seconds, plus what this process spent since. A second counter in
Redis would be a second truth that can disagree with the table the user's usage page reads.
Embeddings stay out of the TOKEN budgets (as before: done once per paper, shared) but count toward dollars.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.common.logging import get_logger
from app.domain.errors import BudgetExceededError

log = get_logger(__name__)


@dataclass
class DaySpend:
    chat_tokens: int = 0                                         # every user, chat models only
    user_tokens: dict[int, int] = field(default_factory=dict)   # per user, chat models only
    provider_usd: dict[str, float] = field(default_factory=dict)   # per provider, chat + embeddings

    @classmethod
    def from_rows(cls, rows) -> "DaySpend":
        """rows: (user_id, provider, is_embed, tokens, usd) per group, from LlmCallRepository.spend_since."""
        spend = cls()
        for user_id, provider, is_embed, tokens, usd in rows:
            spend.add(provider, user_id, int(tokens or 0), float(usd or 0), chat=not is_embed)
        return spend

    def add(self, provider: str, user_id: int | None, tokens: int, usd: float | None, chat: bool = True) -> None:
        if chat:
            self.chat_tokens += tokens
            if user_id is not None:
                self.user_tokens[user_id] = self.user_tokens.get(user_id, 0) + tokens
        if usd:
            self.provider_usd[provider] = self.provider_usd.get(provider, 0.0) + usd


SpendSource = Callable[[datetime], Awaitable[DaySpend]]          # since (midnight UTC) -> what was spent


class DailyBudget:
    def __init__(self, source: SpendSource, *, global_tokens: int = 0, user_tokens: int = 0,
                 provider_usd: dict[str, float] | None = None, cache_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source, self.cache_s, self.clock, self.now = source, cache_s, clock, now
        self.global_tokens, self.user_tokens = global_tokens, user_tokens
        self.provider_usd = {p: usd for p, usd in (provider_usd or {}).items() if usd and usd > 0}
        self._spend: DaySpend | None = None
        self._read_at = 0.0
        self._day: datetime | None = None

    def midnight(self) -> datetime:
        return self.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def seconds_to_reset(self) -> int:
        return int((self.midnight() + timedelta(days=1) - self.now()).total_seconds()) + 1

    async def spend(self) -> DaySpend:
        """Today's spend: re-read from llm_calls when older than cache_s, or when the day changed."""
        day = self.midnight()
        if self._spend is None or day != self._day or self.clock() - self._read_at >= self.cache_s:
            try:
                self._spend = await self.source(day)
            except Exception:                                # noqa: BLE001 (keep the last count, never block)
                log.exception("daily budget: could not read today's spend")
                if self._spend is None or day != self._day:
                    self._spend = DaySpend()
            self._day, self._read_at = day, self.clock()
        return self._spend

    def spent(self, provider: str, user_id: int | None, tokens: int, usd: float | None, chat: bool = True) -> None:
        """A call this process just made (also saved in llm_calls; counted here until the next re-read)."""
        if self._spend is not None:
            self._spend.add(provider, user_id, tokens, usd, chat)

    async def check(self, user_id: int | None) -> None:
        """Raise BudgetExceededError if the app's or this user's chat-token budget for today is used up."""
        spend = await self.spend()
        if self.global_tokens and spend.chat_tokens >= self.global_tokens:
            raise BudgetExceededError(f"the app's shared daily LLM budget ({self.global_tokens:,} tokens) is used "
                                      f"up: it resets at midnight UTC", retry_after=self.seconds_to_reset())
        used = spend.user_tokens.get(user_id, 0) if user_id is not None else 0
        if self.user_tokens and user_id is not None and used >= self.user_tokens:
            raise BudgetExceededError(f"your daily LLM budget ({self.user_tokens:,} tokens) is used up: it resets "
                                      f"at midnight UTC", retry_after=self.seconds_to_reset())

    async def provider_over(self, provider: str) -> str | None:
        """Why this provider may not be used today (its dollar budget is spent), else None."""
        cap = self.provider_usd.get(provider)
        if not cap:
            return None
        used = (await self.spend()).provider_usd.get(provider, 0.0)
        return f"{provider}'s daily budget (${cap:.2f}) is used up (${used:.2f} today)" if used >= cap else None

    async def check_provider(self, provider: str) -> None:
        """For callers with no other provider to switch to (the embedder): raise if its budget is spent."""
        why = await self.provider_over(provider)
        if why:
            raise BudgetExceededError(f"{why}: it resets at midnight UTC", retry_after=self.seconds_to_reset())

    async def summary(self) -> list[dict]:
        """Each budget as numbers, for the admin page: {name, unit, used, limit}; limit None = no limit. The
        per-user budget has no single 'used' (each user has their own: the admin's user list shows them)."""
        spend = await self.spend()
        rows = [dict(name="chat tokens (all users)", unit="tokens", used=spend.chat_tokens,
                     limit=self.global_tokens or None),
                dict(name="chat tokens (each user)", unit="tokens", used=None, limit=self.user_tokens or None)]
        for provider in sorted(set(self.provider_usd) | set(spend.provider_usd)):
            used = round(spend.provider_usd.get(provider, 0.0), 6)
            rows.append(dict(name=f"{provider} dollars", unit="usd", used=used, limit=self.provider_usd.get(provider)))
        return rows

    async def status(self) -> list[str]:
        """Plain lines for the CLI: each budget, used / limit."""
        spend = await self.spend()
        lines = [f"global chat tokens   {spend.chat_tokens:>12,} / "
                 + (f"{self.global_tokens:,}" if self.global_tokens else "no limit")]
        lines.append("per-user chat tokens " + (f"{self.user_tokens:>12,} each" if self.user_tokens else "no limit"))
        for provider in sorted(set(self.provider_usd) | set(spend.provider_usd)):
            cap = self.provider_usd.get(provider)
            lines.append(f"{provider + ' dollars':<20} {spend.provider_usd.get(provider, 0.0):>12.4f} / "
                         + (f"{cap:.2f}" if cap else "no limit"))
        return lines
