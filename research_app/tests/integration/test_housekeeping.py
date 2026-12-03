"""Housekeeping (3 Dec 2026), on the real Postgres: jobs whose queue entry was lost stop showing as 'queued', and
expired OAuth token rows are deleted (revoked but unexpired ones stay: they are how token theft is detected).
The test rows are dated hundreds of days back and the cut-offs chosen so that only they qualify: real data is
never touched. Run: python -m pytest -m integration tests/integration/test_housekeeping.py"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update

from app.dependencies import close_resources
from app.repositories.job_repository import JobRepository
from app.repositories.models import Job, OAuthClient, OAuthToken, User
from app.repositories.oauth_repository import OAuthRepository
from app.repositories.session import session_scope

pytestmark = pytest.mark.integration
EMAIL = "integration-housekeeping@example.invalid"
CLIENT = "housekeeping-test-client"
NOW = datetime.now(timezone.utc)


async def make_user() -> int:
    async with session_scope() as s:
        await s.execute(delete(User).where(User.email == EMAIL))
        user = User(email=EMAIL)
        s.add(user)
        await s.flush()
        return user.id


async def cleanup():
    async with session_scope() as s:
        await s.execute(delete(User).where(User.email == EMAIL))          # jobs + tokens go with it (cascade)
        await s.execute(delete(OAuthClient).where(OAuthClient.client_id == CLIENT))
    await close_resources()


async def test_a_job_queued_for_ages_is_failed_and_a_fresh_one_is_not():
    try:
        user_id = await make_user()
        async with session_scope() as s:
            jobs = JobRepository(s)
            lost = await jobs.create(user_id=user_id, kind="index", params={"topic_id": 1})
            fresh = await jobs.create(user_id=user_id, kind="analyze", params={"topic_id": 1})
            await s.execute(update(Job).where(Job.id == lost.id).values(created_at=NOW - timedelta(days=400)))
        async with session_scope() as s:
            assert await JobRepository(s).fail_never_started(timedelta(days=365)) == 1
        async with session_scope() as s:
            rows = {j.id: j for j in await s.scalars(select(Job).where(Job.user_id == user_id))}
        assert rows[lost.id].status == "failed" and "never started" in rows[lost.id].error
        assert rows[fresh.id].status == "queued"
    finally:
        await cleanup()


async def test_only_long_expired_tokens_are_deleted():
    try:
        user_id = await make_user()
        async with session_scope() as s:
            repo = OAuthRepository(s)
            await repo.add_client(CLIENT, "housekeeping test", {})
            for name, expires, revoked in (("old", NOW - timedelta(days=400), None),
                                           ("valid", NOW + timedelta(days=1), None),
                                           ("revoked", NOW + timedelta(days=1), NOW)):
                await repo.add_token(grant_id="g", kind="refresh", token_hash=f"housekeeping-{name}",
                                     client_id=CLIENT, user_id=user_id, scopes="tracer", resource=None,
                                     expires_at=expires)
                if revoked:
                    await s.execute(update(OAuthToken).where(OAuthToken.token_hash == f"housekeeping-{name}")
                                    .values(revoked_at=revoked))
        async with session_scope() as s:
            assert await OAuthRepository(s).delete_expired(NOW - timedelta(days=300)) == 1
        async with session_scope() as s:
            left = set(await s.scalars(select(OAuthToken.token_hash).where(OAuthToken.client_id == CLIENT)))
        assert left == {"housekeeping-valid", "housekeeping-revoked"}      # revoked stays until it expires
    finally:
        await cleanup()
