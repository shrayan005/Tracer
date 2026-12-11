"""
The admin panel (11 Dec 2026): the web version of the admin's CLI. Admins are SEPARATE accounts (admin_accounts,
services/admin_auth.py) with their own login at /admin/login; `admin_id` below is always an admin account's id.

    users      every account with today's use, and one user's page (latest jobs, connected MCP apps, providers today).
               Lock/unlock: a locked user's sessions, API calls and MCP apps all stop (require_user_id and the OAuth
               token checks read is_active). Sign a user out everywhere; disconnect one of their MCP apps.
    LLM        providers (circuit breaker), the daily budgets, spend per purpose and per day; unblock a provider;
               what one action (a research run, an Ask question, ...) typically costs in tokens.
    jobs       every user's jobs; retry a failed one AS ITS OWNER (it counts toward the owner's budget, as their
               own retry would); the timeline of any job.
    log        every change above is written to admin_actions (which admin, what, to whom, when).

Settings (registration open, budgets, rate limits) stay in .env: the panel shows them, never changes them.
Nothing here makes an LLM call.
"""

from datetime import datetime, timedelta, timezone

from app.domain.errors import ConflictError, NotFoundError
from app.domain.schemas import (ActionCost, ActionCosts, AdminActionInfo, AdminJob, AdminOverview, AdminUser,
                                AdminUserDetail, Budget, ConnectedApp, DayUsage, JobTimeline, ProviderStatus,
                                PurposeSpend, StepShare)
from app.repositories.admin_repository import AdminRepository
from app.repositories.session import UnitOfWork
from app.services.job_service import to_info


ACTION_LABELS = {                       # what an admin calls each action (job kinds, draft stages, Ask)
    "research": "Research run", "draft_outline": "Draft outline", "draft_write": "Draft writing",
    "ideas": "Research ideas", "ask": "Ask question", "analyze": "Analysis", "upload": "PDF upload",
    "index": "Prepare for Ask",
}


def midnight() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


class AdminService:
    def __init__(self, unit_of_work: UnitOfWork, *, auth, jobs, health, gateway, budget, oauth,
                 registration_open: bool = True):
        self.unit_of_work = unit_of_work
        self.auth = auth                    # AuthService (the USERS' logins): end_all_sessions
        self.jobs = jobs                    # JobService: retry, timeline, a user's usage today
        self.health = health                # HealthService: providers (circuit breaker state)
        self.gateway = gateway              # LlmGateway: its providers + breaker, for unblock
        self.budget = budget                # DailyBudget: summary
        self.oauth = oauth                  # TracerOAuthProvider: a user's connected MCP apps
        self.registration_open = registration_open

    # ---------- users ----------

    async def users(self) -> list[AdminUser]:
        async with self.unit_of_work() as session:
            return [to_admin_user(*row) for row in await AdminRepository(session).users(midnight())]

    async def user_detail(self, user_id: int) -> AdminUserDetail:
        user = await self._user(user_id)
        jobs = await self.list_jobs(limit=20, user_id=user_id)
        apps = [ConnectedApp(client_id=cid, name=name, connected_at=first, last_active_at=last)
                for cid, name, first, last in await self.oauth.connected_apps(user_id)]
        usage = await self.jobs.usage(user_id)
        return AdminUserDetail(user=user, jobs=jobs, apps=apps, providers=usage.providers,
                               daily_budget=usage.daily_budget)

    async def set_active(self, admin_id: int, user_id: int, active: bool) -> AdminUser:
        """Lock or unlock. Locking also ends the user's sessions, so unlocking later doesn't bring old logins back."""
        async with self.unit_of_work() as session:
            repo = AdminRepository(session)
            user = await repo.get_user(user_id)
            if user is None:
                raise NotFoundError(f"user {user_id} does not exist")
            changed = user.is_active != active
            if changed:
                user.is_active = active
                await repo.add_action(admin_id, "unlock" if active else "lock", user.email)
        if changed and not active:
            await self.auth.end_all_sessions(user_id)
        return await self._user(user_id)

    async def end_sessions(self, admin_id: int, user_id: int) -> None:
        """Sign the user out of every browser. Their MCP apps keep working: disconnect those one by one, or lock."""
        await self._log_for_user(admin_id, user_id, "end_sessions")
        await self.auth.end_all_sessions(user_id)

    async def disconnect_app(self, admin_id: int, user_id: int, client_id: str) -> None:
        """Cut one MCP app off a user: every token it holds stops at once (as the user's own Disconnect)."""
        await self._user(user_id)
        await self.oauth.disconnect(user_id, client_id)          # NotFoundError if that app isn't connected
        await self._log_for_user(admin_id, user_id, "disconnect_app", detail=f"app {client_id}")

    async def _log_for_user(self, admin_id: int, user_id: int, action: str, detail: str | None = None) -> str:
        async with self.unit_of_work() as session:
            repo = AdminRepository(session)
            user = await repo.get_user(user_id)
            if user is None:
                raise NotFoundError(f"user {user_id} does not exist")
            await repo.add_action(admin_id, action, user.email, detail)
            return user.email

    async def _user(self, user_id: int) -> AdminUser:
        async with self.unit_of_work() as session:
            rows = await AdminRepository(session).users(midnight(), only=user_id)
        if not rows:
            raise NotFoundError(f"user {user_id} does not exist")
        return to_admin_user(*rows[0])

    # ---------- LLM ----------

    async def overview(self) -> AdminOverview:
        since = midnight()
        async with self.unit_of_work() as session:
            repo = AdminRepository(session)
            spend = await repo.spend_by_purpose(since)
            users = await repo.count_users()
            active = await repo.count_active_jobs()
            failed = await repo.count_failed_jobs_since(since)
        return AdminOverview(
            providers=await self.health.providers(), budgets=[Budget(**b) for b in await self.budget.summary()],
            spend=[PurposeSpend(**s) for s in spend], resets_at=since + timedelta(days=1),
            users=users, active_jobs=active, failed_jobs_today=failed, registration_open=self.registration_open)

    async def spend(self, days: int = 1) -> list[PurposeSpend]:
        """Spend per purpose and provider over the last `days` UTC days (1 = today)."""
        async with self.unit_of_work() as session:
            rows = await AdminRepository(session).spend_by_purpose(midnight() - timedelta(days=days - 1))
        return [PurposeSpend(**s) for s in rows]

    async def usage_by_day(self, days: int = 14) -> list[DayUsage]:
        """Per UTC day and provider, the last `days` days (today included)."""
        async with self.unit_of_work() as session:
            rows = await AdminRepository(session).usage_by_day(midnight() - timedelta(days=days - 1))
        return [DayUsage(**r) for r in rows]

    async def action_costs(self, days: int = 30) -> ActionCosts:
        """What one action typically costs in tokens over the last `days` UTC days, and where a research run's
        tokens go. Reads llm_calls and jobs only."""
        since = midnight() - timedelta(days=days - 1)
        async with self.unit_of_work() as session:
            repo = AdminRepository(session)
            rows = await repo.job_costs(since) + await repo.ask_costs(since)
            runs, steps = await repo.research_steps(since)
        actions = [ActionCost(**r, label=ACTION_LABELS.get(r["action"], r["action"].replace("_", " ").capitalize()),
                              estimated=r["action"] == "ask") for r in rows]
        actions.sort(key=lambda a: (-a.median_tokens, a.label))
        total = sum(s["tokens"] for s in steps) or 1
        shares = [StepShare(step=s["step"], tokens=round(s["tokens"] / runs), calls=round(s["calls"] / runs, 1),
                            share=s["tokens"] / total) for s in steps if s["tokens"]]
        shares.sort(key=lambda s: -s.tokens)
        return ActionCosts(days=days, actions=actions, research_runs=runs, research_steps=shares)

    async def unblock(self, admin_id: int, provider: str | None) -> list[ProviderStatus]:
        """Forget the circuit breaker's block of one provider (or all): the CLI's `llm unblock`. Useful after
        raising a limit; a provider that is still limited is simply blocked again by its next failure."""
        breaker = getattr(self.gateway, "health", None)
        if breaker is None:
            raise ConflictError("the circuit breaker is off (LLM_CIRCUIT_BREAKER=false): nothing is blocked")
        chosen = [p for p in self.gateway.providers if provider in (None, p.name)]
        if not chosen:
            raise NotFoundError(f"no LLM provider named {provider!r}")
        for p in chosen:
            await breaker.clear(p)
        async with self.unit_of_work() as session:
            await AdminRepository(session).add_action(admin_id, "unblock", provider or "all providers")
        return await self.health.providers()

    # ---------- jobs ----------

    async def list_jobs(self, status: str | None = None, limit: int = 50,
                        user_id: int | None = None) -> list[AdminJob]:
        async with self.unit_of_work() as session:
            repo = AdminRepository(session)
            rows = await repo.jobs(status, limit, user_id)
            usage = await repo.job_usage([job.id for job, _ in rows])
        return [AdminJob(**to_info(job, *usage.get(job.id, (0, 0.0))).model_dump(), user_id=job.user_id,
                         user_email=email) for job, email in rows]

    async def retry_job(self, admin_id: int, job_id: int) -> AdminJob:
        """Start a failed job again, as a NEW job of its owner (their budget and their one-research-at-a-time
        rule apply, exactly as if they had clicked Retry)."""
        owner = await self._owner(job_id)
        info = await self.jobs.retry(job_id, owner)
        email = await self._log_for_user(admin_id, owner, "retry_job", detail=f"job {job_id} -> new job {info.id}")
        return AdminJob(**info.model_dump(), user_id=owner, user_email=email)

    async def job_timeline(self, job_id: int) -> JobTimeline:
        return await self.jobs.timeline(job_id, await self._owner(job_id))

    async def _owner(self, job_id: int) -> int:
        async with self.unit_of_work() as session:
            owner = await AdminRepository(session).job_owner(job_id)
        if owner is None:
            raise NotFoundError(f"job {job_id} does not exist")
        return owner

    # ---------- the log ----------

    async def log_cli(self, action: str, target: str, detail: str | None = None) -> None:
        """A change made from the server's CLI (no admin account): `admin create`, `llm unblock`..."""
        async with self.unit_of_work() as session:
            await AdminRepository(session).add_action(None, action, target, detail)

    async def actions(self, limit: int = 100) -> list[AdminActionInfo]:
        async with self.unit_of_work() as session:
            rows = await AdminRepository(session).actions(limit)
        return [AdminActionInfo(id=a.id, created_at=a.created_at, admin_email=email, action=a.action,
                                target=a.target, detail=a.detail) for a, email in rows]


def to_admin_user(user, tokens: int, cost: float, jobs: int, last_job_at) -> AdminUser:
    return AdminUser(id=user.id, email=user.email, display_name=user.display_name, created_at=user.created_at,
                     is_active=user.is_active, has_password=user.password_hash is not None,
                     has_google=user.google_sub is not None, tokens_today=tokens, cost_today_usd=cost, jobs=jobs,
                     last_job_at=last_job_at)
