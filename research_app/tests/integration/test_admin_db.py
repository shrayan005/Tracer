"""The admin repository's queries across users (11 Dec 2026), on real Postgres: today's tokens and dollars per user,
job counts, spend per purpose, usage per job and the admin log.
Run with: python -m pytest -m integration tests/integration/test_admin_db.py"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select

from app.dependencies import close_resources
from app.repositories.admin_repository import AdminRepository
from app.repositories.job_repository import JobRepository
from app.repositories.models import AdminAccount, AdminAction, Job, LlmCall, User
from app.repositories.session import session_scope

pytestmark = pytest.mark.integration
EMAILS = ("integration-admin-a@example.invalid", "integration-admin-b@example.invalid")
ADMIN = "integration-admin-root@example.invalid"


def call(user_id, purpose, provider, status="ok", tokens=100, cost="0.001", run_id=None, created_at=None):
    row = LlmCall(user_id=user_id, run_id=run_id, purpose=purpose, provider=provider, model="m", status=status,
                  attempt=1, input_tokens=tokens, output_tokens=0, thinking_tokens=0, latency_ms=5,
                  cost_usd=Decimal(cost) if cost else None)
    if created_at is not None:
        row.created_at = created_at
    return row


async def test_admin_queries_across_users():
    midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        async with session_scope() as s:
            a, b, root = User(email=EMAILS[0]), User(email=EMAILS[1]), AdminAccount(email=ADMIN, password_hash="x")
            s.add_all([a, b, root])
            await s.flush()
            jobs = JobRepository(s)
            failed = await jobs.create(user_id=b.id, kind="analyze", params={"topic_id": 1})
            await jobs.fail(failed.id, "boom")
            await jobs.create(user_id=b.id, kind="analyze", params={"topic_id": 2})
            s.add_all([
                call(b.id, "screen", "zz-test", tokens=1000, run_id=failed.id),
                call(b.id, "embed", "zz-test", tokens=5000, cost="0.0005"),      # not chat tokens, but dollars
                call(b.id, "screen", "zz-test", status="error", tokens=0, cost=None),
                call(b.id, "screen", "zz-test", tokens=7777, created_at=midnight - timedelta(hours=1)),  # yesterday
            ])
            ids = (a.id, b.id, failed.id, root.id)
        async with session_scope() as s:
            repo = AdminRepository(s)
            rows = {u.email: (tokens, cost, count) for u, tokens, cost, count, _ in await repo.users(midnight)}
            assert rows[EMAILS[0]] == (0, 0.0, 0)
            assert rows[EMAILS[1]] == (1000, pytest.approx(0.0015), 2)
            only = await repo.users(midnight, only=ids[1])
            assert [u.email for u, *_ in only] == [EMAILS[1]]
            spend = {(r["purpose"], r["provider"]): r for r in await repo.spend_by_purpose(midnight)}
            screen = spend[("screen", "zz-test")]
            assert (screen["calls"], screen["failed"], screen["tokens"]) == (2, 1, 1000)
            assert spend[("embed", "zz-test")]["tokens"] == 5000
            assert (await repo.job_usage([ids[2]]))[ids[2]] == (1000, pytest.approx(0.001))
            failed_jobs = await repo.jobs("failed", limit=200)
            assert (ids[2], EMAILS[1]) in [(j.id, email) for j, email in failed_jobs]
            assert await repo.job_owner(ids[2]) == ids[1] and await repo.job_owner(-1) is None
            assert await repo.count_failed_jobs_since(midnight) >= 1 and await repo.count_active_jobs() >= 1
            await repo.add_action(ids[3], "lock", EMAILS[1])
            await repo.add_action(None, "make_admin", EMAILS[0], "from the CLI")
        async with session_scope() as s:
            newest = await AdminRepository(s).actions(limit=2)
            assert [(x.action, email) for x, email in newest] == [("make_admin", None), ("lock", ADMIN)]
            days = [r for r in await AdminRepository(s).usage_by_day(midnight - timedelta(days=1))
                    if r["provider"] == "zz-test"]
            assert [(r["day"], r["tokens"]) for r in days] == [((midnight - timedelta(days=1)).date(), 7777),
                                                               (midnight.date(), 6000)]
            mine = [(j.id, email) for j, email in await AdminRepository(s).jobs(user_id=ids[1])]
            assert len(mine) == 2 and mine[1] == (ids[2], EMAILS[1])          # only b's jobs, newest first
    finally:
        async with session_scope() as s:
            users = select(User.id).where(User.email.in_(EMAILS))
            await s.execute(delete(LlmCall).where(LlmCall.provider == "zz-test"))
            await s.execute(delete(AdminAction).where(AdminAction.target.in_((*EMAILS, ADMIN))))
            await s.execute(delete(Job).where(Job.user_id.in_(users)))
            await s.execute(delete(User).where(User.email.in_(EMAILS)))
            await s.execute(delete(AdminAccount).where(AdminAccount.email == ADMIN))
        await close_resources()


async def test_what_one_action_costs():
    """Per kind of finished job: median / 10th / 90th percentile tokens; draft stages apart; Ask questions grouped
    from call timing; a research run's steps. Everything is dated in 2100, so only this test's rows are counted."""
    future = datetime(2100, 1, 1, tzinfo=timezone.utc)
    since = future - timedelta(days=1)
    email = "integration-admin-costs@example.invalid"
    try:
        async with session_scope() as s:
            user = User(email=email)
            s.add(user)
            await s.flush()

            def job(kind, params=None, status="done"):
                return Job(user_id=user.id, kind=kind, params=params or {}, status=status, finished_at=future)
            runs = [job("research") for _ in range(3)]
            outline, write, prepare = job("draft", {"stage": "outline"}), job("draft", {"stage": "write"}), job("index")
            unfinished = job("research", status="failed")
            s.add_all([*runs, outline, write, prepare, unfinished])
            await s.flush()
            at = lambda seconds: future + timedelta(seconds=seconds)   # noqa: E731
            s.add_all([
                # research runs of 10k, 20k and 30k tokens: read is most of each; one failed attempt in all
                *[call(user.id, "read", "zz-test", tokens=n * 8000, run_id=r.id, created_at=at(1))
                  for n, r in enumerate(runs, start=1)],
                *[call(user.id, "screen", "zz-test", tokens=n * 2000, run_id=r.id, created_at=at(1))
                  for n, r in enumerate(runs, start=1)],
                call(user.id, "screen", "zz-test", status="error", tokens=0, run_id=runs[0].id, created_at=at(1)),
                call(user.id, "read", "zz-test", tokens=99999, run_id=unfinished.id, created_at=at(1)),  # not done
                call(None, "read", "zz-test", tokens=55555, run_id=runs[0].id, created_at=at(1)),  # an eval's call
                call(user.id, "draft_light", "zz-test", tokens=2000, run_id=outline.id, created_at=at(2)),
                call(user.id, "draft", "zz-test", tokens=25000, run_id=write.id, created_at=at(3)),
                # Ask: one plain question, then an agent question of 3 steps (a few seconds apart), 10 min later
                call(user.id, "chat", "zz-test", tokens=3000, created_at=at(100)),
                call(user.id, "agent", "zz-test", tokens=2000, created_at=at(700)),
                call(user.id, "agent", "zz-test", tokens=2000, created_at=at(705)),
                call(user.id, "agent", "zz-test", tokens=3000, created_at=at(712)),
            ])
        async with session_scope() as s:
            repo = AdminRepository(s)
            jobs = {r["action"]: r for r in await repo.job_costs(since)}
            assert set(jobs) == {"research", "draft_outline", "draft_write", "index"}
            research = jobs["research"]
            assert (research["count"], research["median_tokens"]) == (3, 20000)
            assert research["low_tokens"] == 12000 and research["high_tokens"] == 28000      # 10th / 90th percentile
            assert research["failed_share"] == pytest.approx(1 / 7)
            assert jobs["draft_outline"]["median_tokens"] == 2000 and jobs["draft_write"]["median_tokens"] == 25000
            assert (jobs["index"]["count"], jobs["index"]["median_tokens"]) == (1, 0)          # no LLM call: 0
            ask = await repo.ask_costs(since)
            assert [(r["count"], r["low_tokens"], r["high_tokens"]) for r in ask] == [(2, 3400, 6600)]
            assert ask[0]["median_tokens"] == 5000
            runs_count, steps = await repo.research_steps(since)
            assert runs_count == 3
            assert {s["step"]: (s["tokens"], s["calls"]) for s in steps} == {"read": (48000, 3), "screen": (12000, 4)}
    finally:
        async with session_scope() as s:
            await s.execute(delete(LlmCall).where(LlmCall.provider == "zz-test"))
            await s.execute(delete(Job).where(Job.user_id.in_(select(User.id).where(User.email == email))))
            await s.execute(delete(User).where(User.email == email))
        await close_resources()
