"""Admin login (11 Dec 2026): separate admin accounts, their own short sessions and cookie, slowed guessing.
Fakes: Redis and the admin_accounts table in memory."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.dependencies import get_admin_auth_service, get_auth_service
from app.domain.errors import AuthError, ConflictError, InvalidInputError, TooManyAttemptsError
from app.main import app
from app.services import admin_auth as admin_auth_module
from app.services.admin_auth import AdminAuthService, AdminAuthSettings, session_key
from tests.unit.test_auth import FAST, Clock, FakeRedis

GOOD = "a long admin password"
ACCOUNTS: dict[str, SimpleNamespace] = {}


class FakeAccounts:
    def __init__(self, session):
        pass

    async def get(self, admin_id):
        return next((a for a in ACCOUNTS.values() if a.id == admin_id), None)

    async def get_by_email(self, email):
        return ACCOUNTS.get(email.strip().lower())

    async def create(self, email, password_hash):
        account = SimpleNamespace(id=len(ACCOUNTS) + 1, email=email, password_hash=password_hash, is_active=True,
                                  created_at=datetime(2026, 12, 11, tzinfo=timezone.utc), last_login_at=None)
        ACCOUNTS[email] = account
        return account

    async def all(self):
        return list(ACCOUNTS.values())


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


@pytest.fixture(autouse=True)
def fake_accounts(monkeypatch):
    ACCOUNTS.clear()
    monkeypatch.setattr(admin_auth_module, "AdminAccountRepository", FakeAccounts)


def service(redis=None, clock=None, **settings) -> AdminAuthService:
    return AdminAuthService(fake_unit_of_work, redis or FakeRedis(), AdminAuthSettings(**settings), hasher=FAST,
                            clock=clock or Clock())


async def test_an_admin_is_created_on_the_server_and_logs_in():
    redis = FakeRedis()
    s = service(redis)
    await s.create("Root@Example.com", GOOD)
    assert ACCOUNTS["root@example.com"].password_hash.startswith("$argon2")
    token, me = await s.login("root@example.com", GOOD, "1.2.3.4")
    assert me.email == "root@example.com" and me.last_login_at is not None
    assert token not in str(redis.data) and redis.ttls[session_key(token)] == 60 * 60   # idle 60 min
    assert await s.admin_id_for(token) == me.id
    with pytest.raises(ConflictError):
        await s.create("root@example.com", GOOD)
    with pytest.raises(InvalidInputError):
        await s.create("x@example.com", "short")


async def test_every_failure_says_the_same_thing_and_a_disabled_admin_is_refused():
    clock = Clock()
    s = service(clock=clock)
    await s.create("root@example.com", GOOD)
    for email, password in (("root@example.com", "wrong password!!"), ("nobody@example.com", GOOD)):
        with pytest.raises(AuthError, match="^wrong email or password$"):
            await s.login(email, password, "1.2.3.4")
    token, me = await s.login("root@example.com", GOOD, "1.2.3.4")
    clock.now += 1
    await s.set_active("root@example.com", False)
    assert await s.admin_id_for(token) is None                 # disabling ends the sessions at once
    with pytest.raises(AuthError, match="^wrong email or password$"):
        await s.login("root@example.com", GOOD, "1.2.3.4")
    with pytest.raises(AuthError):
        await s.me(me.id)


async def test_guessing_is_slowed_per_email_and_per_ip():
    s = service(login_per_email_per_hour=3, login_per_ip_per_hour=100)
    await s.create("root@example.com", GOOD)
    for _ in range(3):
        with pytest.raises(AuthError):
            await s.login("root@example.com", "wrong password!!", "1.2.3.4")
    with pytest.raises(TooManyAttemptsError) as e:
        await s.login("root@example.com", GOOD, "5.6.7.8")      # even the right password waits now
    assert e.value.retry_after > 0
    t = service(login_per_ip_per_hour=2, login_per_email_per_hour=100)
    for email in ("a@example.com", "b@example.com"):
        with pytest.raises(AuthError):
            await t.login(email, GOOD, "9.9.9.9")
    with pytest.raises(TooManyAttemptsError):
        await t.login("c@example.com", GOOD, "9.9.9.9")


async def test_sessions_are_short_slide_while_used_and_always_end():
    clock = Clock()
    s = service(clock=clock, idle_minutes=60, session_hours=12)
    await s.create("root@example.com", GOOD)
    token, me = await s.login("root@example.com", GOOD, "1.2.3.4")
    for _ in range(11):                       # used every 55 minutes: still in after ~10 hours
        clock.now += 55 * 60
        assert await s.admin_id_for(token) == me.id
    clock.now += 2 * 3600                     # past 12 hours after the login: over, however recently used
    assert await s.admin_id_for(token) is None


async def test_a_new_password_ends_every_admin_session():
    clock = Clock()
    s = service(clock=clock)
    await s.create("root@example.com", GOOD)
    token, _ = await s.login("root@example.com", GOOD, "1.2.3.4")
    clock.now += 1
    await s.set_password("root@example.com", "another long password")
    assert await s.admin_id_for(token) is None


# ---------- over HTTP ----------

@pytest.fixture
async def client():
    auth = service()
    await auth.create("root@example.com", GOOD)
    app.dependency_overrides[get_admin_auth_service] = lambda: auth
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_the_admin_cookie_goes_only_to_the_admin_api(client):
    r = await client.post("/api/admin/auth/login", json={"email": "root@example.com", "password": GOOD})
    assert r.status_code == 200 and r.json()["email"] == "root@example.com"
    cookie = r.headers["set-cookie"].lower()
    assert "rpa_admin=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "path=/api/admin" in cookie and "token" not in r.text
    assert (await client.get("/api/admin/auth/me")).status_code == 200
    assert (await client.post("/api/admin/auth/logout")).status_code == 204
    assert (await client.get("/api/admin/auth/me")).status_code == 401


async def test_a_wrong_admin_password_is_a_401_and_a_user_session_is_not_an_admin_session(client):
    r = await client.post("/api/admin/auth/login", json={"email": "root@example.com", "password": "wrong password!!"})
    assert r.status_code == 401 and r.json()["detail"] == "wrong email or password"

    async def user_7(_token):
        return 7
    app.dependency_overrides[get_auth_service] = lambda: SimpleNamespace(user_id_for=user_7)   # a logged-in USER
    client.cookies.set("rpa_session", "a-real-user-session")
    r = await client.get("/api/admin/users")
    assert (r.status_code, r.json()) == (401, {"detail": "admin login required"})
