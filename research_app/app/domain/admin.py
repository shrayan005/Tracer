"""The admin panel (11 Dec 2026): every user, every job, the LLM spend of the whole app, and a log of what admins
changed. Admins are SEPARATE accounts (admin_accounts) with their own login: `python -m app.cli admin create EMAIL`."""

from datetime import date, datetime

from pydantic import BaseModel

from app.domain.health import ProviderStatus
from app.domain.jobs import JobInfo
from app.domain.users import ConnectedApp, ProviderUsage


class AdminMe(BaseModel):
    """The logged-in admin (an admin account, never a research user)."""
    id: int
    email: str
    created_at: datetime
    last_login_at: datetime | None = None


class AdminUser(BaseModel):
    """One account, with what it used today (UTC). Never the password hash: only whether there is one."""
    id: int
    email: str
    display_name: str | None = None
    created_at: datetime
    is_active: bool                  # False = locked: no login, no API, no MCP app
    has_password: bool
    has_google: bool
    tokens_today: int                # chat models, as in the daily budget (embeddings left out)
    cost_today_usd: float
    jobs: int                        # every job the user ever started
    last_job_at: datetime | None = None


class AdminUserUpdate(BaseModel):
    """PATCH /api/admin/users/{id}: lock (false) or unlock (true) the account."""
    is_active: bool


class AdminJob(JobInfo):
    """A job of any user: a JobInfo plus whose it is."""
    user_id: int
    user_email: str


class AdminUserDetail(BaseModel):
    """One user's page: the account, their latest jobs, the MCP apps that can act as them, and today's providers."""
    user: AdminUser
    jobs: list[AdminJob]
    apps: list[ConnectedApp]
    providers: list[ProviderUsage]   # today, as on the user's own usage meter
    daily_budget: int                # their chat-token budget (0 = no limit)


class DayUsage(BaseModel):
    """One UTC day of LLM calls on one provider: for the usage chart."""
    day: date
    provider: str
    calls: int
    failed: int
    tokens: int                      # successful calls, embeddings included (this is what ran)
    cost_usd: float


class Budget(BaseModel):
    """One daily budget (UTC day, counted from llm_calls): what is used, and the limit (None = no limit)."""
    name: str                        # "chat tokens (all users)", "chat tokens (each user)", "gemini dollars"
    unit: str                        # tokens / usd
    used: float | None = None        # None for the per-user budget: each user has their own count (see the users)
    limit: float | None = None


class ActionCost(BaseModel):
    """What ONE action typically costs in LLM tokens over a period: a research run, a draft stage, an Ask question.
    Typical = the median (one huge run doesn't move it); low/high = the 10th and 90th percentile."""
    action: str                      # research, draft_outline, draft_write, ideas, upload, analyze, index, ask
    label: str                       # "Research run", "Ask question", ...
    count: int                       # how many finished in the period
    median_tokens: int
    low_tokens: int
    high_tokens: int
    median_calls: float              # LLM attempts per action, failed retries included
    failed_share: float              # failed attempts / all attempts (0..1)
    estimated: bool = False          # Ask: no job id, so questions are grouped from the calls' timing


class StepShare(BaseModel):
    """One step of an average research run (plan, screen, read, ...): its tokens and calls per run."""
    step: str
    tokens: int
    calls: float
    share: float                     # of the run's tokens (0..1)


class ActionCosts(BaseModel):
    """The admin's "what does one action cost" view (11 Dec 2026): for a feel of what users' work spends."""
    days: int
    actions: list[ActionCost]        # most typical tokens first
    research_runs: int               # the runs the steps below are averaged over
    research_steps: list[StepShare]  # most tokens first


class PurposeSpend(BaseModel):
    """Today's calls of one purpose on one provider (plan, screen, ask, embed, ...)."""
    purpose: str
    provider: str
    calls: int
    failed: int
    tokens: int                      # successful calls
    cost_usd: float


class AdminOverview(BaseModel):
    """The LLM side of the whole app, today (UTC): providers, budgets, spend per purpose, and how many users and
    jobs. Reads Redis and one day of llm_calls: no LLM call."""
    providers: list[ProviderStatus]
    budgets: list[Budget]
    spend: list[PurposeSpend]
    resets_at: datetime              # next midnight UTC
    users: int
    active_jobs: int                 # queued or running, every user
    failed_jobs_today: int
    registration_open: bool          # a setting (REGISTRATION_OPEN in .env): shown, never changed from the web


class AdminActionInfo(BaseModel):
    """One line of the admin log."""
    id: int
    created_at: datetime
    admin_email: str | None = None   # None = the server's CLI (or an admin account deleted since)
    action: str
    target: str
    detail: str | None = None


class UnblockRequest(BaseModel):
    provider: str | None = None      # None = every provider
