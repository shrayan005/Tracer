"""Login (step 7.3): passwords, sessions, guessing protection, and the HTTP endpoints. Fakes: no Redis, no DB."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from argon2 import PasswordHasher

from app.dependencies import get_auth_service, get_job_service, get_research_service
from app.domain.errors import AuthError, ConflictError, ForbiddenError, InvalidInputError, TooManyAttemptsError
from app.main import app
from app.services import auth_service as auth_module
from app.services.auth_service import AuthService, AuthSettings, token_key

FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)    # real argon2, tiny cost: quick tests
GOOD = "correct horse battery"


class FakeRedis:
    def __init__(self):
        self.data, self.ttls = {}, {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key], self.ttls[key] = value.encode() if isinstance(value, str) else value, ex

    async def delete(self, key):
        return int(self.data.pop(key, None) is not None)          # like Redis: how many keys were removed

    async def getdel(self, key):
        return self.data.pop(key, None)

    async def expire(self, key, seconds):
        self.ttls[key] = seconds

    async def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    async def ttl(self, key):
        return self.ttls[key] if key in self.data and self.ttls.get(key) else -2


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


USERS: dict[str, SimpleNamespace] = {}


class FakeUsers:
    def __init__(self, session):
        pass

    async def get(self, user_id):
        return next((u for u in USERS.values() if u.id == user_id), None)

    async def get_by_email(self, email):
        return USERS.get(email.strip().lower())

    async def create(self, email, password_hash, display_name=None):
        user = SimpleNamespace(id=len(USERS) + 1, email=email, password_hash=password_hash,
                               display_name=display_name, is_active=True)
        USERS[email] = user
        return user


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


class FakeOAuth:
    """The OAuth token table: which users had every connected app's tokens ended."""
    revoked: list[int] = []

    def __init__(self, session):
        pass

    async def revoke_all_for_user(self, user_id, now):
        FakeOAuth.revoked.append(user_id)
        return 0


@pytest.fixture(autouse=True)
def fake_users(monkeypatch):
    USERS.clear()
    FakeOAuth.revoked.clear()
    monkeypatch.setattr(auth_module, "UserRepository", FakeUsers)
    monkeypatch.setattr(auth_module, "OAuthRepository", FakeOAuth)


def service(redis=None, **settings) -> AuthService:
    return AuthService(fake_unit_of_work, redis or FakeRedis(), AuthSettings(**settings), hasher=FAST)


# ---------- the service ----------

async def test_password_is_stored_only_as_an_argon2_hash():
    await service().register("Ana@Example.com", GOOD, "Ana")
    stored = USERS["ana@example.com"].password_hash               # the email is stored lower-case
    assert stored.startswith("$argon2") and GOOD not in stored


async def test_register_checks_input_and_duplicates():
    s = service()
    with pytest.raises(InvalidInputError, match="valid email"):
        await s.register("not-an-email", GOOD)
    with pytest.raises(InvalidInputError, match="10-128 characters"):
        await s.register("ana@example.com", "short")
    await s.register("ana@example.com", GOOD)
    with pytest.raises(ConflictError, match="already exists"):
        await s.register("ANA@example.com", GOOD)
    with pytest.raises(ForbiddenError, match="registration is closed"):
        await service(registration_open=False).register("bo@example.com", GOOD, client_ip="1.2.3.4")


async def test_cli_registration_works_while_web_registration_is_closed():
    """`cli users add` (no client IP) is how the admin adds accounts when REGISTRATION_OPEN=false."""
    s = service(registration_open=False)
    user = await s.register("bo@example.com", GOOD)
    assert user.email == "bo@example.com"
    with pytest.raises(ForbiddenError, match="registration is closed"):
        await s.register("cy@example.com", GOOD, client_ip="1.2.3.4")


async def test_login_creates_a_session_that_redis_stores_only_hashed():
    redis = FakeRedis()
    s = service(redis, session_days=14)
    await s.register("ana@example.com", GOOD)
    token, user = await s.login("ana@example.com", GOOD, "1.2.3.4")
    assert len(token) >= 40 and token not in str(redis.data)        # only sha256(token) is a key
    assert redis.ttls[token_key(token)] == 14 * 86400
    assert await s.user_id_for(token) == user.id
    assert await s.user_id_for("made-up-token") is None and await s.user_id_for(None) is None
    await s.logout(token)
    assert await s.user_id_for(token) is None                       # logout ends it on the server


async def test_every_failure_says_the_same_thing():
    s = service()
    await s.register("ana@example.com", GOOD)
    for email, password in (("ana@example.com", "wrong password!!"), ("nobody@example.com", GOOD)):
        with pytest.raises(AuthError) as error:
            await s.login(email, password, "1.2.3.4")
        assert str(error.value) == "wrong email or password"        # no hint which emails exist


async def test_an_account_without_a_password_cannot_log_in():
    USERS["local@localhost"] = SimpleNamespace(id=9, email="local@localhost", password_hash=None,
                                               display_name=None, is_active=True)
    with pytest.raises(AuthError):
        await service().login("local@localhost", "", "1.2.3.4")


LOCK = "login-lock:email-ip:ana@example.com:6.6.6.6"


async def test_too_many_failures_lock_that_email_from_that_ip_for_a_doubling_while_that_always_ends():
    redis = FakeRedis()
    s = service(redis, max_failures_per_email=3, failure_window_minutes=15, lock_base_seconds=30,
                lock_max_minutes=15)
    await s.register("ana@example.com", GOOD)
    for _ in range(3):
        with pytest.raises(AuthError):
            await s.login("ana@example.com", "wrong password!!", "6.6.6.6")
    assert redis.ttls["login-fail:email-ip:ana@example.com:6.6.6.6"] == 15 * 60
    with pytest.raises(TooManyAttemptsError) as blocked:
        await s.login("ana@example.com", GOOD, "6.6.6.6")         # even the right password, for now
    assert blocked.value.retry_after == 30
    await s.login("ana@example.com", GOOD, "1.2.3.4")             # the owner, from their own IP: not locked out
    locks = []
    for _ in range(7):                                             # each lock runs out, the next try fails
        await redis.delete(LOCK)                                   # (FakeRedis: expiry done by hand)
        with pytest.raises(AuthError):
            await s.login("ana@example.com", "wrong password!!", "6.6.6.6")
        locks.append(redis.ttls[LOCK])
    assert locks == [60, 120, 240, 480, 900, 900, 900]             # doubling, capped: never for good
    await redis.delete(LOCK)
    await s.login("ana@example.com", GOOD, "6.6.6.6")             # after the lock: in again
    assert await redis.get("login-fail:email-ip:ana@example.com:6.6.6.6") is None


async def test_a_guess_spread_over_many_ips_makes_the_email_wait_out_the_window():
    redis = FakeRedis()
    s = service(redis, max_failures_per_email_all_ips=4, max_failures_per_email=3, failure_window_minutes=15)
    await s.register("ana@example.com", GOOD)
    for i in range(4):                                             # 4 IPs, one wrong try each: no IP is locked
        with pytest.raises(AuthError):
            await s.login("ana@example.com", "wrong password!!", f"10.0.0.{i}")
    with pytest.raises(TooManyAttemptsError) as blocked:
        await s.login("ana@example.com", GOOD, "1.2.3.4")
    assert blocked.value.retry_after == 15 * 60                    # the window's end: it always ends


async def test_too_many_failures_from_one_ip_block_that_ip():
    redis = FakeRedis()
    s = service(redis, max_failures_per_ip=2, failure_window_minutes=15)
    await s.register("ana@example.com", GOOD)
    for email in ("a@example.com", "b@example.com"):
        with pytest.raises(AuthError):
            await s.login(email, GOOD, "6.6.6.6")
    with pytest.raises(TooManyAttemptsError) as blocked:
        await s.login("ana@example.com", GOOD, "6.6.6.6")
    assert blocked.value.retry_after == 15 * 60
    await s.login("ana@example.com", GOOD, "1.2.3.4")             # another IP (the real one, behind a proxy)


def test_lock_seconds_double_and_stop_at_the_cap():
    assert [auth_module.lock_seconds(n, 30, 900) for n in (0, 1, 2, 5, 100)] == [30, 60, 120, 900, 900]


async def test_sessions_slide_but_end_at_their_maximum_age():
    redis, clock = FakeRedis(), Clock()
    s = AuthService(fake_unit_of_work, redis, AuthSettings(session_days=14, session_max_days=30), hasher=FAST,
                    clock=clock)
    await s.register("ana@example.com", GOOD)
    token, user = await s.login("ana@example.com", GOOD, "1.2.3.4")
    for day in (13, 26):                                           # used regularly: it slides ...
        clock.now += 13 * 86400
        assert await s.user_id_for(token) == user.id
    assert redis.ttls[token_key(token)] == 4 * 86400               # ... but only up to day 30
    clock.now += 4 * 86400
    assert await s.user_id_for(token) is None
    assert token_key(token) not in redis.data


async def test_a_session_saved_before_the_maximum_age_existed_ends():
    redis = FakeRedis()
    await redis.set(token_key("old-token"), "1")                   # the old format: only the user id
    assert await service(redis).user_id_for("old-token") is None


async def test_setting_a_password_ends_every_session_of_that_user():
    redis, clock = FakeRedis(), Clock()
    s = AuthService(fake_unit_of_work, redis, AuthSettings(), hasher=FAST, clock=clock)
    await s.register("ana@example.com", GOOD)
    await s.register("bo@example.com", GOOD)
    phone, ana = await s.login("ana@example.com", GOOD, "1.2.3.4")
    laptop, _ = await s.login("ana@example.com", GOOD, "1.2.3.4")
    other, bo = await s.login("bo@example.com", GOOD, "1.2.3.4")
    clock.now += 60
    await s.set_password("ana@example.com", "a brand new password")
    assert await s.user_id_for(phone) is None and await s.user_id_for(laptop) is None
    assert await s.user_id_for(other) == bo.id                     # other users keep theirs
    clock.now += 1
    fresh, _ = await s.login("ana@example.com", "a brand new password", "1.2.3.4")
    assert await s.user_id_for(fresh) == ana.id                    # a login after the reset works


async def test_sign_up_is_limited_per_ip_but_not_for_the_admins_cli():
    s = service(register_max_per_ip=2)
    await s.register("a@example.com", GOOD, client_ip="5.5.5.5")
    with pytest.raises(InvalidInputError):
        await s.register("not-an-email", GOOD, client_ip="5.5.5.5")      # failed tries count too
    with pytest.raises(TooManyAttemptsError) as blocked:
        await s.register("c@example.com", GOOD, client_ip="5.5.5.5")
    assert blocked.value.retry_after == 1800                         # token bucket: 2 an hour, one more in 30 min
    await s.register("d@example.com", GOOD, client_ip="7.7.7.7")         # another IP
    await s.register("e@example.com", GOOD)                              # the CLI: no IP, no limit


async def test_a_successful_login_resets_the_email_counter():
    redis = FakeRedis()
    s = service(redis, max_failures_per_email=3)
    await s.register("ana@example.com", GOOD)
    for _ in range(2):
        with pytest.raises(AuthError):
            await s.login("ana@example.com", "wrong password!!", "1.2.3.4")
    await s.login("ana@example.com", GOOD, "1.2.3.4")
    assert await redis.get("login-fail:email-ip:ana@example.com:1.2.3.4") is None


# ---------- the HTTP endpoints ----------

@pytest.fixture
async def client():
    auth = service()
    app.dependency_overrides[get_auth_service] = lambda: auth
    app.dependency_overrides[get_research_service] = lambda: SimpleNamespace()
    app.dependency_overrides[get_job_service] = lambda: SimpleNamespace()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.mark.parametrize("method, path", [("GET", "/api/topics"), ("GET", "/api/topics/1"), ("GET", "/api/jobs"),
                                          ("GET", "/api/jobs/1"), ("POST", "/api/research"), ("GET", "/api/auth/me")])
async def test_everything_but_health_and_login_needs_a_session(client, method, path):
    r = await client.request(method, path, json={"topic": "creatine"})
    assert r.status_code == 401 and r.json() == {"detail": "not logged in"}


async def test_register_login_me_logout(client):
    r = await client.post("/api/auth/register", json={"email": "ana@example.com", "password": GOOD,
                                                      "display_name": "Ana"})
    assert r.status_code == 201 and r.json() == {"id": 1, "email": "ana@example.com", "display_name": "Ana"}
    cookie = r.headers["set-cookie"].lower()
    assert "rpa_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "token" not in r.text                                     # the token is never in the body
    assert (await client.get("/api/auth/me")).json()["email"] == "ana@example.com"
    assert (await client.post("/api/auth/logout")).status_code == 204
    assert (await client.get("/api/auth/me")).status_code == 401    # the old cookie no longer works
    r = await client.post("/api/auth/login", json={"email": "ana@example.com", "password": GOOD})
    assert r.status_code == 200 and (await client.get("/api/auth/me")).status_code == 200


async def test_login_errors_over_http(client):
    await client.post("/api/auth/register", json={"email": "ana@example.com", "password": GOOD})
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"email": "ana@example.com", "password": "wrong password!!"})
    assert r.status_code == 401 and r.json()["detail"] == "wrong email or password"
    assert (await client.post("/api/auth/register", json={"email": "x", "password": GOOD})).status_code == 400
    assert (await client.post("/api/auth/register",
                              json={"email": "ana@example.com", "password": GOOD})).status_code == 409
    for _ in range(5):
        await client.post("/api/auth/login", json={"email": "ana@example.com", "password": "wrong password!!"})
    r = await client.post("/api/auth/login", json={"email": "ana@example.com", "password": GOOD})
    assert r.status_code == 429 and r.headers["retry-after"] == "30"        # the first, shortest lock


async def test_sign_up_over_http_is_limited_per_ip(client):
    codes = [(await client.post("/api/auth/register", json={"email": f"u{i}@example.com", "password": GOOD}))
             .status_code for i in range(11)]
    assert codes == [201] * 10 + [429]                                       # default: 10 an hour per IP


async def test_a_locked_users_session_stops_working(client):
    await client.post("/api/auth/register", json={"email": "ana@example.com", "password": GOOD})
    assert (await client.get("/api/auth/me")).status_code == 200
    USERS["ana@example.com"].is_active = False                       # the admin locks the account
    assert (await client.get("/api/topics")).status_code == 401      # every endpoint, not only /me


async def test_an_unknown_email_costs_one_verify_not_a_hash_too():
    """The dummy hash is made once per process: a new service per request must not hash again (the timing would
    say which emails have accounts)."""
    calls = []

    class Counting(PasswordHasher):
        def hash(self, password, **kw):
            calls.append("hash")
            return super().hash(password, **kw)

    hasher = Counting(time_cost=2, memory_cost=8, parallelism=1)       # its own cost: its own cached dummy
    for _ in range(3):                                                  # three requests, three service objects
        s = AuthService(fake_unit_of_work, FakeRedis(), AuthSettings(), hasher=hasher)
        with pytest.raises(AuthError):
            await s.login("nobody@example.com", GOOD, "1.2.3.4")
    assert calls == ["hash"]
