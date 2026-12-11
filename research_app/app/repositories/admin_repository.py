"""Data access for the admin panel (11 Dec 2026): queries across EVERY user, which the other repositories never
make (they are always scoped to one owner). Only AdminService uses this; it checks that the caller is an admin."""

from datetime import datetime, timedelta

from sqlalchemy import case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import AdminAccount, AdminAction, Job, LlmCall, User

CHAT_TOKENS = case((LlmCall.purpose != "embed",
                    LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens), else_=0)


class AdminRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    # ---------- users ----------

    async def get_user(self, user_id: int) -> User | None:
        return await self.session.get(User, user_id)

    async def users(self, since: datetime, limit: int = 500, only: int | None = None) -> list[tuple]:
        """Every user (oldest first; `only`: just that one) with (user, chat tokens since, dollars since, job count,
        last job at). Tokens leave out embeddings, as the daily budget does; dollars count everything paid for."""
        usage = (select(LlmCall.user_id.label("user_id"),
                        func.coalesce(func.sum(CHAT_TOKENS), 0).label("tokens"),
                        func.coalesce(func.sum(LlmCall.cost_usd), 0).label("cost"))
                 .where(LlmCall.status == "ok", LlmCall.created_at >= since)
                 .group_by(LlmCall.user_id).subquery())
        jobs = (select(Job.user_id.label("user_id"), func.count().label("jobs"), func.max(Job.created_at).label("last"))
                .group_by(Job.user_id).subquery())
        query = (select(User, func.coalesce(usage.c.tokens, 0), func.coalesce(usage.c.cost, 0),
                        func.coalesce(jobs.c.jobs, 0), jobs.c.last)
                 .outerjoin(usage, usage.c.user_id == User.id)
                 .outerjoin(jobs, jobs.c.user_id == User.id)
                 .order_by(User.id).limit(limit))
        if only is not None:
            query = query.where(User.id == only)
        rows = (await self.session.execute(query)).all()
        return [(user, int(tokens), float(cost), int(count), last) for user, tokens, cost, count, last in rows]

    async def count_users(self) -> int:
        return int(await self.session.scalar(select(func.count()).select_from(User)) or 0)

    # ---------- jobs ----------

    async def jobs(self, status: str | None = None, limit: int = 50,
                   user_id: int | None = None) -> list[tuple[Job, str]]:
        """The newest jobs (job, owner's email): of every user, or of `user_id`; `status`: only queued/running/..."""
        query = select(Job, User.email).join(User, User.id == Job.user_id).order_by(Job.id.desc()).limit(limit)
        if status is not None:
            query = query.where(Job.status == status)
        if user_id is not None:
            query = query.where(Job.user_id == user_id)
        return [(job, email) for job, email in (await self.session.execute(query)).all()]

    async def job_usage(self, job_ids: list[int]) -> dict[int, tuple[int, float]]:
        """(tokens, dollars) of the successful LLM calls of each job (llm_calls.run_id = the job id), in one query."""
        if not job_ids:
            return {}
        rows = (await self.session.execute(
            select(LlmCall.run_id,
                   func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens), 0),
                   func.coalesce(func.sum(LlmCall.cost_usd), 0))
            .where(LlmCall.run_id.in_(job_ids), LlmCall.status == "ok").group_by(LlmCall.run_id))).all()
        return {run_id: (int(tokens), float(cost)) for run_id, tokens, cost in rows}

    async def job_owner(self, job_id: int) -> int | None:
        return await self.session.scalar(select(Job.user_id).where(Job.id == job_id))

    async def count_active_jobs(self) -> int:
        return int(await self.session.scalar(
            select(func.count()).select_from(Job).where(Job.status.in_(("queued", "running")))) or 0)

    async def count_failed_jobs_since(self, since: datetime) -> int:
        return int(await self.session.scalar(
            select(func.count()).select_from(Job).where(Job.status == "failed", Job.finished_at >= since)) or 0)

    # ---------- LLM spend ----------

    async def spend_by_purpose(self, since: datetime) -> list[dict]:
        """Every call since a moment, per purpose and provider: calls, failed attempts, tokens and dollars of the
        successful ones. Most tokens first. Embeddings count here (unlike the token budgets): this is what ran."""
        ok = LlmCall.status == "ok"
        tokens = LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens
        rows = (await self.session.execute(
            select(LlmCall.purpose, LlmCall.provider, func.count(), func.count().filter(~ok),
                   func.coalesce(func.sum(case((ok, tokens), else_=0)), 0),
                   func.coalesce(func.sum(case((ok, LlmCall.cost_usd), else_=0)), 0))
            .where(LlmCall.created_at >= since)
            .group_by(LlmCall.purpose, LlmCall.provider)
            .order_by(func.sum(case((ok, tokens), else_=0)).desc(), LlmCall.purpose))).all()
        return [dict(purpose=p, provider=pr, calls=c, failed=f, tokens=int(t), cost_usd=float(cost))
                for p, pr, c, f, t, cost in rows]

    async def usage_by_day(self, since: datetime) -> list[dict]:
        """Every call since a moment, per UTC day and provider: calls, failed attempts, tokens and dollars of the
        successful ones (embeddings included). Oldest day first: the dashboard's usage chart."""
        ok = LlmCall.status == "ok"
        tokens = LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens
        day = func.date(func.timezone("UTC", LlmCall.created_at))
        rows = (await self.session.execute(
            select(day, LlmCall.provider, func.count(), func.count().filter(~ok),
                   func.coalesce(func.sum(case((ok, tokens), else_=0)), 0),
                   func.coalesce(func.sum(case((ok, LlmCall.cost_usd), else_=0)), 0))
            .where(LlmCall.created_at >= since)
            .group_by(day, LlmCall.provider).order_by(day, LlmCall.provider))).all()
        return [dict(day=d, provider=p, calls=c, failed=f, tokens=int(t), cost_usd=float(cost))
                for d, p, c, f, t, cost in rows]

    # ---------- what one action costs (11 Dec 2026) ----------

    async def job_costs(self, since: datetime) -> list[dict]:
        """Per kind of finished job (a draft per stage: outline / write): how many, and the median, 10th and 90th
        percentile of their tokens, the median LLM attempts, and the failed attempts. A job's calls are the ones
        with run_id = the job id AND the job owner's user_id (an eval run's id could equal a job id: never its user).
        Jobs that made no LLM call count too, as 0 (Prepare runs on local models)."""
        ok = LlmCall.status == "ok"
        tokens = LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens
        action = case((Job.kind == "draft", func.concat("draft_", func.coalesce(Job.params["stage"].astext, "write"))),
                      else_=Job.kind)
        per_job = (select(action.label("action"),
                          func.coalesce(func.sum(case((ok, tokens), else_=0)), 0).label("tokens"),
                          func.count(LlmCall.id).label("calls"),
                          func.count(LlmCall.id).filter(LlmCall.status != "ok").label("failed"))
                   .outerjoin(LlmCall, (LlmCall.run_id == Job.id) & (LlmCall.user_id == Job.user_id))
                   .where(Job.status == "done", Job.finished_at >= since)
                   .group_by(Job.id, action).subquery())
        return await self._percentiles(per_job)

    async def ask_costs(self, since: datetime, gap_seconds: int = 45) -> list[dict]:
        """Ask questions (chat / agent calls outside any job). They carry no question id, so the calls are grouped
        by timing: one user's calls with less than `gap_seconds` between them are one question (an agent's steps
        follow each other within seconds). An estimate, and labelled so."""
        ok = LlmCall.status == "ok"
        tokens = LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens
        previous = func.lag(LlmCall.created_at).over(partition_by=LlmCall.user_id, order_by=LlmCall.created_at)
        calls = (select(LlmCall.user_id, LlmCall.created_at, case((ok, tokens), else_=0).label("tokens"),
                        case((ok, 0), else_=1).label("failed"),
                        case((or_(previous.is_(None), LlmCall.created_at - previous > timedelta(seconds=gap_seconds)),
                              1), else_=0).label("starts"))
                 .where(LlmCall.purpose.in_(("chat", "agent")), LlmCall.run_id.is_(None),
                        LlmCall.user_id.is_not(None), LlmCall.created_at >= since).subquery())
        numbered = select(calls, func.sum(calls.c.starts).over(partition_by=calls.c.user_id,
                                                               order_by=calls.c.created_at).label("question")).subquery()
        per_question = (select(literal("ask").label("action"),
                               func.sum(numbered.c.tokens).label("tokens"), func.count().label("calls"),
                               func.sum(numbered.c.failed).label("failed"))
                        .group_by(numbered.c.user_id, numbered.c.question).subquery())
        return await self._percentiles(per_question)

    async def _percentiles(self, per_action) -> list[dict]:
        c = per_action.c
        rows = (await self.session.execute(
            select(c.action, func.count(),
                   func.percentile_cont(0.5).within_group(c.tokens), func.percentile_cont(0.1).within_group(c.tokens),
                   func.percentile_cont(0.9).within_group(c.tokens), func.percentile_cont(0.5).within_group(c.calls),
                   func.coalesce(func.sum(c.failed), 0), func.coalesce(func.sum(c.calls), 0))
            .group_by(c.action))).all()
        return [dict(action=a, count=n, median_tokens=round(med or 0), low_tokens=round(low or 0),
                     high_tokens=round(high or 0), median_calls=float(calls or 0),
                     failed_share=(int(failed) / int(attempts)) if attempts else 0.0)
                for a, n, med, low, high, calls, failed, attempts in rows]

    async def research_steps(self, since: datetime) -> tuple[int, list[dict]]:
        """(finished research runs, per step of the pipeline (an LLM purpose): tokens and calls per run on average)."""
        runs = (select(Job.id, Job.user_id).where(Job.kind == "research", Job.status == "done",
                                                  Job.finished_at >= since).subquery())
        count = int(await self.session.scalar(select(func.count()).select_from(runs)) or 0)
        if not count:
            return 0, []
        ok = LlmCall.status == "ok"
        tokens = LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens
        rows = (await self.session.execute(
            select(LlmCall.purpose, func.coalesce(func.sum(case((ok, tokens), else_=0)), 0), func.count())
            .join(runs, (runs.c.id == LlmCall.run_id) & (runs.c.user_id == LlmCall.user_id))
            .group_by(LlmCall.purpose))).all()
        return count, [dict(step=p, tokens=int(t), calls=int(n)) for p, t, n in rows]

    # ---------- the admin log ----------

    async def add_action(self, admin_id: int | None, action: str, target: str, detail: str | None = None) -> None:
        self.session.add(AdminAction(admin_id=admin_id, action=action, target=target[:320], detail=detail))
        await self.session.flush()

    async def actions(self, limit: int = 100) -> list[tuple[AdminAction, str | None]]:
        """The newest admin actions first, with the admin's email (None = the CLI, or a deleted admin account)."""
        rows = (await self.session.execute(
            select(AdminAction, AdminAccount.email).outerjoin(AdminAccount, AdminAccount.id == AdminAction.admin_id)
            .order_by(AdminAction.id.desc()).limit(limit))).all()
        return [(action, email) for action, email in rows]
