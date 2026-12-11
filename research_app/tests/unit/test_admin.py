"""The admin panel (11 Dec 2026): who may use it, the rules of each action, and the log. A fake repository in
memory: no database (the SQL is checked against Postgres in tests/integration/test_admin_db.py). Admin LOGIN is
tested in test_admin_auth.py."""

from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.dependencies import get_admin_auth_service, get_admin_service
from app.domain.errors import ConflictError, NotFoundError
from app.domain.schemas import AdminMe, JobInfo, ProviderStatus, UsageInfo
from app.main import app
from app.services import admin_service as admin_module
from app.services.admin_service import AdminService

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
PUBLIC = {"/api/admin/auth/login", "/api/admin/auth/logout"}      # the only admin routes without the admin cookie


def user(id, email, *, active=True):
    return SimpleNamespace(id=id, email=email, display_name=None, created_at=NOW, is_active=active,
                           password_hash="$argon2...", google_sub=None)


def job(id, user_id, status="failed"):
    return SimpleNamespace(id=id, user_id=user_id, kind="research", params={"topic": "creatine"}, status=status,
                           progress=[], topic_id=None, error="boom" if status == "failed" else None, retry_of=None,
                           created_at=NOW, started_at=NOW, finished_at=NOW)


class Db:
    """What the fake repository reads and writes."""
    def __init__(self):
        self.users = {2: user(2, "ana@example.com"), 3: user(3, "bo@example.com", active=False)}
        self.jobs = {41: job(41, 2), 42: job(42, 2, "done"), 43: job(43, 3, "done")}
        self.actions: list[tuple] = []


DB = Db()


class FakeAdminRepo:
    def __init__(self, session):
        pass

    async def get_user(self, user_id):
        return DB.users.get(user_id)

    async def users(self, since, limit=500, only=None):
        return [(u, 100 * u.id, 0.01 * u.id, sum(j.user_id == u.id for j in DB.jobs.values()), None)
                for u in DB.users.values() if only in (None, u.id)]

    async def count_users(self):
        return len(DB.users)

    async def jobs(self, status=None, limit=50, user_id=None):
        return [(j, DB.users[j.user_id].email) for j in sorted(DB.jobs.values(), key=lambda j: -j.id)
                if status in (None, j.status) and user_id in (None, j.user_id)][:limit]

    async def job_usage(self, job_ids):
        return {41: (1234, 0.002)}

    async def job_owner(self, job_id):
        return DB.jobs[job_id].user_id if job_id in DB.jobs else None

    async def count_active_jobs(self):
        return 0

    async def count_failed_jobs_since(self, since):
        return 1

    async def spend_by_purpose(self, since):
        return [dict(purpose="screen", provider="groq", calls=3, failed=1, tokens=900, cost_usd=0.0)]

    async def usage_by_day(self, since):
        return [dict(day=date(2026, 12, 10), provider="groq", calls=4, failed=0, tokens=800, cost_usd=0.0)]

    async def job_costs(self, since):
        cost = dict(count=2, low_tokens=1, high_tokens=9, median_calls=1.0, failed_share=0.0)
        return [dict(action="ideas", median_tokens=2800, **cost), dict(action="research", median_tokens=42000, **cost),
                dict(action="draft_write", median_tokens=26000, **cost), dict(action="new_kind", median_tokens=5, **cost)]

    async def ask_costs(self, since, gap_seconds=45):
        return [dict(action="ask", count=30, median_tokens=3400, low_tokens=2300, high_tokens=9100, median_calls=1.0,
                     failed_share=0.1)]

    async def research_steps(self, since):
        return 2, [dict(step="plan", tokens=1300, calls=2), dict(step="read", tokens=63000, calls=10),
                   dict(step="search_review", tokens=0, calls=1)]

    async def add_action(self, admin_id, action, target, detail=None):
        DB.actions.append((admin_id, action, target, detail))

    async def actions(self, limit=100):
        return [(SimpleNamespace(id=i, created_at=NOW, action=a, target=t, detail=d),
                 "root@example.com" if admin else None) for i, (admin, a, t, d) in enumerate(DB.actions)][::-1]


class FakeAuth:
    def __init__(self):
        self.ended: list[int] = []

    async def end_all_sessions(self, user_id):
        self.ended.append(user_id)


class FakeJobs:
    def __init__(self):
        self.retried: list[tuple] = []

    async def retry(self, job_id, user_id):
        self.retried.append((job_id, user_id))
        return JobInfo(id=99, kind="research", params={}, status="queued", created_at=NOW, retry_of=job_id)

    async def timeline(self, job_id, user_id):
        return SimpleNamespace(job_id=job_id, owner=user_id)

    async def usage(self, user_id):
        return UsageInfo(tokens_today=200, cost_today_usd=0.0, daily_budget=250_000, remaining=249_800,
                         resets_at=NOW, providers=[])


class FakeOAuth:
    def __init__(self):
        self.apps = {2: [("c-1", "Claude", NOW, NOW)]}

    async def connected_apps(self, user_id):
        return self.apps.get(user_id, [])

    async def disconnect(self, user_id, client_id):
        if not any(cid == client_id for cid, *_ in self.apps.get(user_id, [])):
            raise NotFoundError(f"no app {client_id} is connected to this user")
        self.apps[user_id] = [a for a in self.apps[user_id] if a[0] != client_id]


class FakeBreaker:
    def __init__(self):
        self.cleared: list[str] = []

    async def clear(self, provider):
        self.cleared.append(provider.name)


class FakeHealth:
    async def providers(self):
        return [ProviderStatus(provider="groq", model="m", state="ok", message="groq: ok")]


class FakeBudget:
    async def summary(self):
        return [dict(name="chat tokens (all users)", unit="tokens", used=900, limit=2_000_000)]


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    global DB
    DB = Db()
    monkeypatch.setattr(admin_module, "AdminRepository", FakeAdminRepo)


def service(breaker_on=True) -> AdminService:
    providers = [SimpleNamespace(name="groq"), SimpleNamespace(name="gemini")]
    gateway = SimpleNamespace(providers=providers, health=FakeBreaker() if breaker_on else None)
    return AdminService(fake_unit_of_work, auth=FakeAuth(), jobs=FakeJobs(), health=FakeHealth(), gateway=gateway,
                        budget=FakeBudget(), oauth=FakeOAuth(), registration_open=False)


# ---------- who may use it ----------

class FakeAdminAuth:
    """Only the cookie 'admin-token' is an admin session (admin account 1)."""
    async def admin_id_for(self, token):
        return 1 if token == "admin-token" else None

    async def me(self, admin_id):
        return AdminMe(id=admin_id, email="root@example.com", created_at=NOW)


def admin_routes() -> list[tuple[str, str]]:
    found = [(method.upper(), path.replace("{user_id}", "2").replace("{job_id}", "41").replace("{client_id}", "c-1"))
             for path, operations in app.openapi()["paths"].items()
             if path.startswith("/api/admin") and path not in PUBLIC
             for method in operations]
    assert len(found) >= 13, found                        # the guard below must see every admin route
    return found


@pytest.fixture
async def client():
    app.dependency_overrides[get_admin_auth_service] = lambda: FakeAdminAuth()
    shared = service()                                    # one service for the whole test: its fakes keep state
    app.dependency_overrides[get_admin_service] = lambda: shared
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_every_admin_route_needs_the_admin_login(client):
    """Found through the OpenAPI schema, so a route added LATER without the guard fails here too. A research user's
    session cookie is not an admin login."""
    client.cookies.set("rpa_session", "a-user-session")
    for method, path in admin_routes():
        r = await client.request(method, path, json={"is_active": False})
        assert (r.status_code, r.json()) == (401, {"detail": "admin login required"}), (method, path)
    assert DB.actions == [] and DB.users[2].is_active                # and nothing changed


async def test_an_admin_uses_the_panel_over_http(client):
    client.cookies.set("rpa_admin", "admin-token")
    users = (await client.get("/api/admin/users")).json()
    assert [u["email"] for u in users] == ["ana@example.com", "bo@example.com"]
    assert users[0]["has_password"] is True and "password_hash" not in users[0]
    detail = (await client.get("/api/admin/users/2")).json()
    assert [j["id"] for j in detail["jobs"]] == [42, 41] and detail["apps"][0]["name"] == "Claude"
    assert detail["daily_budget"] == 250_000
    r = await client.patch("/api/admin/users/2", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert (await client.delete("/api/admin/users/2/apps/c-1")).status_code == 204
    assert (await client.delete("/api/admin/users/2/apps/c-1")).status_code == 404
    overview = (await client.get("/api/admin/overview")).json()
    assert overview["registration_open"] is False and overview["spend"][0]["purpose"] == "screen"
    assert (await client.get("/api/admin/usage?days=14")).json()[0]["day"] == "2026-12-10"
    assert (await client.get("/api/admin/usage?days=500")).status_code == 422
    failed = (await client.get("/api/admin/jobs?status=failed")).json()
    assert [(j["id"], j["user_email"], j["tokens"]) for j in failed] == [(41, "ana@example.com", 1234)]
    assert [j["id"] for j in (await client.get("/api/admin/jobs?user_id=3")).json()] == [43]
    assert (await client.post("/api/admin/jobs/41/retry")).status_code == 202
    log = (await client.get("/api/admin/actions")).json()
    assert [a["action"] for a in log] == ["retry_job", "disconnect_app", "lock"]
    assert log[0]["admin_email"] == "root@example.com"


# ---------- users ----------

async def test_locking_ends_the_users_sessions_and_each_real_change_is_logged():
    s = service()
    locked = await s.set_active(1, 2, False)
    assert locked.is_active is False and s.auth.ended == [2]
    await s.set_active(1, 2, False)                       # no change: nothing logged, no second sign-out
    await s.set_active(1, 2, True)
    assert DB.actions == [(1, "lock", "ana@example.com", None), (1, "unlock", "ana@example.com", None)]
    assert s.auth.ended == [2]


async def test_actions_on_a_missing_user_are_a_404():
    s = service()
    for call in (s.set_active(1, 404, False), s.end_sessions(1, 404), s.disconnect_app(1, 404, "c-1"),
                 s.user_detail(404)):
        with pytest.raises(NotFoundError):
            await call
    assert DB.actions == []


async def test_sign_out_everywhere_and_disconnect_an_app_are_logged():
    s = service()
    await s.end_sessions(1, 2)
    await s.disconnect_app(1, 2, "c-1")
    assert s.auth.ended == [2] and s.oauth.apps[2] == []
    assert DB.actions == [(1, "end_sessions", "ana@example.com", None),
                          (1, "disconnect_app", "ana@example.com", "app c-1")]


# ---------- jobs ----------

async def test_a_retry_runs_as_the_jobs_owner_not_as_the_admin():
    s = service()
    new = await s.retry_job(1, 41)
    assert s.jobs.retried == [(41, 2)]                     # the owner's budget and rules apply
    assert (new.id, new.user_id, new.user_email) == (99, 2, "ana@example.com")
    assert DB.actions == [(1, "retry_job", "ana@example.com", "job 41 -> new job 99")]
    with pytest.raises(NotFoundError):
        await s.retry_job(1, 404)


async def test_the_timeline_of_any_users_job():
    assert (await service().job_timeline(43)).owner == 3


# ---------- LLM ----------

async def test_unblock_one_provider_or_all():
    s = service()
    await s.unblock(1, "gemini")
    await s.unblock(1, None)
    assert s.gateway.health.cleared == ["gemini", "groq", "gemini"]
    assert [a[2] for a in DB.actions] == ["gemini", "all providers"]
    with pytest.raises(NotFoundError):
        await s.unblock(1, "openai")
    with pytest.raises(ConflictError, match="circuit breaker is off"):
        await service(breaker_on=False).unblock(1, None)


async def test_the_overview_puts_providers_budgets_and_spend_together():
    o = await service().overview()
    assert o.users == 2 and o.failed_jobs_today == 1 and o.providers[0].provider == "groq"
    assert o.budgets[0].limit == 2_000_000 and o.spend[0].tokens == 900


async def test_changes_from_the_cli_are_logged_with_no_admin():
    await service().log_cli("admin_create", "root@example.com", "from the CLI")
    assert DB.actions == [(None, "admin_create", "root@example.com", "from the CLI")]


async def test_what_one_action_costs_most_tokens_first_with_labels_and_steps_per_run(client):
    client.cookies.set("rpa_admin", "admin-token")
    r = await client.get("/api/admin/costs?days=30")
    assert r.status_code == 200
    body = r.json()
    assert [a["label"] for a in body["actions"]] == ["Research run", "Draft writing", "Ask question",
                                                     "Research ideas", "New kind"]
    assert [a["estimated"] for a in body["actions"]] == [False, False, True, False, False]   # only Ask is a guess
    assert body["research_runs"] == 2
    steps = [(s["step"], s["tokens"], s["calls"]) for s in body["research_steps"]]
    assert steps == [("read", 31500, 5.0), ("plan", 650, 1.0)]                # per run; a 0-token step is left out
    assert body["research_steps"][0]["share"] == pytest.approx(63000 / 64300)
    assert (await client.get("/api/admin/costs?days=91")).status_code == 422
