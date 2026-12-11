"""Emailed codes (login step 2, sign-up proof) and password reset by email (9 Dec 2026). Fakes: no Redis, no DB, no
SMTP: FakeEmail keeps what would have been sent."""

import asyncio
import re
from types import SimpleNamespace

import httpx
import pytest

from app.dependencies import get_auth_service, get_job_service, get_oauth_provider, get_research_service
from app.domain.errors import (AuthError, ConflictError, EmailError, ForbiddenError, InvalidInputError,
                               TooManyAttemptsError, WrongCodeError)
from app.domain.schemas import CodeChallenge
from app.main import app
from app.services.auth_service import AuthService, AuthSettings, challenge_key, email_hint, reset_key
from app.services.oauth_provider import PendingAuthorization
from tests.unit.test_auth import FAST, GOOD, USERS, Clock, FakeRedis, fake_unit_of_work
from tests.unit.test_auth import fake_users  # noqa: F401  (autouse: the fake user table)

NEW = "a brand new password"


class FakeEmail:
    def __init__(self, fail: bool = False):
        self.sent: list[tuple[str, str, str]] = []
        self.fail = fail

    async def send(self, to, subject, text):
        if self.fail:
            raise EmailError("the email could not be sent: please try again in a minute")
        self.sent.append((to, subject, text))

    def last_code(self) -> str:
        return re.search(r"\b(\d{6})\b", self.sent[-1][2]).group(1)

    def last_link_token(self) -> str:
        return re.search(r"token=([\w-]+)", self.sent[-1][2]).group(1)


def service(email=None, redis=None, clock=None, **settings) -> AuthService:
    return AuthService(fake_unit_of_work, redis or FakeRedis(), AuthSettings(**settings), hasher=FAST,
                       clock=clock or Clock(), email=email)


async def account(auth: AuthService, address="ana@example.com") -> None:
    await auth.register(address, GOOD, "Ana")                     # the admin's way: no code needed


async def emails_sent():
    """Let the reset email's background task run."""
    for _ in range(3):
        await asyncio.sleep(0)


# ---------- login code ----------

async def test_the_right_password_gives_a_challenge_and_the_code_gives_the_session():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    step = await auth.start_login("Ana@Example.com", GOOD, "1.2.3.4")
    assert isinstance(step, CodeChallenge) and step.purpose == "login" and step.email_hint == "an***@example.com"
    to, subject, text = email.sent[-1]
    code = email.last_code()
    assert to == "ana@example.com" and code in subject and code in text
    stored = str(auth.redis.data[challenge_key(step.challenge)])
    assert code not in stored and step.challenge not in stored            # only the hashes are kept
    token, user = await auth.verify_code(step.challenge, f" {code} ")
    assert user.email == "ana@example.com" and await auth.user_id_for(token) == user.id
    with pytest.raises(AuthError, match="expired"):                       # a code works once
        await auth.verify_code(step.challenge, code)


async def test_a_wrong_password_sends_no_code():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    with pytest.raises(AuthError, match="wrong email or password"):
        await auth.start_login("ana@example.com", "wrong password!!", "1.2.3.4")
    assert email.sent == []


async def test_wrong_codes_count_down_then_the_attempt_ends():
    email = FakeEmail()
    auth = service(email, code_max_tries=3)
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    right = email.last_code()
    wrong = "000000" if right != "000000" else "111111"
    with pytest.raises(WrongCodeError, match="2 tries left"):
        await auth.verify_code(step.challenge, wrong)
    with pytest.raises(WrongCodeError, match="1 try left"):
        await auth.verify_code(step.challenge, wrong)
    with pytest.raises(AuthError, match="too many wrong codes"):
        await auth.verify_code(step.challenge, wrong)
    with pytest.raises(AuthError, match="expired"):                       # even the right code is too late now
        await auth.verify_code(step.challenge, right)


async def test_a_code_only_works_for_its_own_login():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    first = await auth.start_login("ana@example.com", GOOD, "ip")
    first_code = email.last_code()
    second = await auth.start_login("ana@example.com", GOOD, "ip")
    if email.last_code() != first_code:
        with pytest.raises(WrongCodeError):
            await auth.verify_code(second.challenge, first_code)
    await auth.verify_code(first.challenge, first_code)


async def test_a_new_code_waits_replaces_the_old_one_and_is_limited():
    email, clock = FakeEmail(), Clock()
    auth = service(email, clock=clock, code_resend_seconds=60, code_max_sends=2)
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    old = email.last_code()
    with pytest.raises(TooManyAttemptsError) as too_soon:
        await auth.resend_code(step.challenge)
    assert too_soon.value.retry_after == 60
    clock.now += 61
    again = await auth.resend_code(step.challenge)
    assert again.challenge == step.challenge and len(email.sent) == 2
    if email.last_code() != old:
        with pytest.raises(WrongCodeError):
            await auth.verify_code(step.challenge, old)
    clock.now += 61
    with pytest.raises(AuthError, match="too many codes"):                # code_max_sends reached
        await auth.resend_code(step.challenge)


async def test_a_locked_account_cannot_finish_its_login():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    USERS["ana@example.com"].is_active = False
    with pytest.raises(AuthError):
        await auth.verify_code(step.challenge, email.last_code())


async def test_an_email_failure_is_reported_not_hidden():
    auth = service(FakeEmail(fail=True))
    await account(auth)
    with pytest.raises(EmailError):
        await auth.start_login("ana@example.com", GOOD, "ip")


async def test_without_email_set_up_login_and_sign_up_work_as_before():
    auth = service(None)
    token, user = await auth.start_signup("ana@example.com", GOOD, "Ana", "ip")
    assert await auth.user_id_for(token) == user.id
    token, _ = await auth.start_login("ana@example.com", GOOD, "ip")
    assert await auth.user_id_for(token) == user.id and not auth.password_reset
    # or with email set up but the login code switched off
    auth = service(FakeEmail(), login_code=False)
    await account(auth, "bo@example.com")
    assert isinstance(await auth.start_login("bo@example.com", GOOD, "ip"), tuple)


# ---------- sign-up code ----------

async def test_sign_up_creates_the_account_only_with_the_code():
    email = FakeEmail()
    auth = service(email)
    step = await auth.start_signup("New@Example.com", GOOD, "Nia", "ip")
    assert step.purpose == "signup" and USERS == {}                       # nothing created yet
    assert "sign-up code" in email.sent[-1][1]
    token, user = await auth.verify_code(step.challenge, email.last_code())
    assert user.email == "new@example.com" and user.display_name == "Nia"
    assert USERS["new@example.com"].password_hash.startswith("$argon2")
    assert await auth.user_id_for(token) == user.id


async def test_sign_up_with_a_taken_address_looks_the_same_and_tells_the_owner():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    step = await auth.start_signup("ana@example.com", "someone else's pw", None, "ip")
    assert isinstance(step, CodeChallenge) and step.purpose == "signup"   # the same answer as a new address
    to, subject, text = email.sent[-1]
    assert to == "ana@example.com" and "already have one" in text and not re.search(r"\b\d{6}\b", text)
    with pytest.raises(AuthError):
        await auth.verify_code(step.challenge, "123456")


async def test_an_address_taken_while_the_code_travelled_is_refused():
    email = FakeEmail()
    auth = service(email)
    step = await auth.start_signup("ana@example.com", GOOD, None, "ip")
    await account(auth)                                                   # e.g. the admin, meanwhile
    with pytest.raises(ConflictError):
        await auth.verify_code(step.challenge, email.last_code())


async def test_sign_up_codes_keep_the_closed_switch_and_the_per_ip_limit():
    with pytest.raises(ForbiddenError):
        await service(FakeEmail(), registration_open=False).start_signup("a@example.com", GOOD, None, "ip")
    auth = service(FakeEmail(), register_max_per_ip=2)
    for i in range(2):
        await auth.start_signup(f"u{i}@example.com", GOOD, None, "9.9.9.9")
    with pytest.raises(TooManyAttemptsError):
        await auth.start_signup("u3@example.com", GOOD, None, "9.9.9.9")


def test_email_hint_hides_most_of_the_address():
    assert email_hint("shrayan@gmail.com") == "sh***@gmail.com" and email_hint("a@b.co") == "a***@b.co"


# ---------- password reset ----------

async def test_reset_link_works_once_sets_the_password_and_ends_every_session():
    email, clock = FakeEmail(), Clock()
    auth = service(email, clock=clock, web_base_url="https://trace.example.org/")
    await account(auth)
    old_token, _ = await auth.login("ana@example.com", GOOD, "ip")
    clock.now += 1                                                        # the session is older than the reset
    await auth.forgot_password("Ana@Example.com", "ip")
    await emails_sent()
    assert "https://trace.example.org/reset-password?token=" in email.sent[-1][2]
    token = email.last_link_token()
    assert token not in str(auth.redis.data)                              # only its hash is stored
    await auth.reset_password(token, NEW)
    assert await auth.user_id_for(old_token) is None                      # logged out everywhere
    await auth.login("ana@example.com", NEW, "ip")                        # the new password works
    with pytest.raises(AuthError):
        await auth.login("ana@example.com", GOOD, "ip")
    with pytest.raises(InvalidInputError, match="invalid, already used or expired"):
        await auth.reset_password(token, "another new password")


async def test_an_unknown_address_gets_the_same_answer_and_no_email():
    email = FakeEmail()
    auth = service(email)
    await auth.forgot_password("nobody@example.com", "ip")                # no error, nothing to see
    await emails_sent()
    assert email.sent == []


async def test_only_the_newest_reset_link_works():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    await auth.forgot_password("ana@example.com", "ip")
    await emails_sent()
    first = email.last_link_token()
    await auth.forgot_password("ana@example.com", "ip")
    await emails_sent()
    assert reset_key(first) not in auth.redis.data
    with pytest.raises(InvalidInputError):
        await auth.reset_password(first, NEW)
    await auth.reset_password(email.last_link_token(), NEW)


async def test_a_too_short_password_does_not_use_up_the_link():
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    await auth.forgot_password("ana@example.com", "ip")
    await emails_sent()
    with pytest.raises(InvalidInputError, match="10-128"):
        await auth.reset_password(email.last_link_token(), "short")
    await auth.reset_password(email.last_link_token(), NEW)


async def test_reset_requests_are_limited_per_ip_and_quietly_per_address():
    email = FakeEmail()
    auth = service(email, reset_max_per_ip=3, reset_max_per_email=2)
    await account(auth)
    for _ in range(3):
        await auth.forgot_password("ana@example.com", "5.5.5.5")
    await emails_sent()
    assert len(email.sent) == 2                                           # the 3rd: same answer, no email
    with pytest.raises(TooManyAttemptsError):
        await auth.forgot_password("ana@example.com", "5.5.5.5")


async def test_a_reset_lifts_the_login_lock():
    email = FakeEmail()
    auth = service(email, max_failures_per_email=2)
    await account(auth)
    for _ in range(2):
        with pytest.raises(AuthError):
            await auth.login("ana@example.com", "wrong password!!", "ip")
    await auth.forgot_password("ana@example.com", "ip")
    await emails_sent()
    await auth.reset_password(email.last_link_token(), NEW, "ip")
    await auth.login("ana@example.com", NEW, "ip")                        # not locked any more


async def test_reset_without_email_set_up_says_so():
    with pytest.raises(EmailError, match="not set up"):
        await service(None).forgot_password("ana@example.com", "ip")


# ---------- over HTTP ----------

@pytest.fixture
async def web():
    email = FakeEmail()
    auth = service(email)
    app.dependency_overrides[get_auth_service] = lambda: auth
    app.dependency_overrides[get_research_service] = lambda: SimpleNamespace()
    app.dependency_overrides[get_job_service] = lambda: SimpleNamespace()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield SimpleNamespace(client=c, email=email, auth=auth)
    app.dependency_overrides.clear()


async def test_sign_up_and_login_over_http_need_the_code(web):
    c, email = web.client, web.email
    r = await c.post("/api/auth/register", json={"email": "ana@example.com", "password": GOOD})
    assert r.status_code == 202 and r.json()["purpose"] == "signup" and "set-cookie" not in r.headers
    r = await c.post("/api/auth/verify", json={"challenge": r.json()["challenge"], "code": email.last_code()})
    assert r.status_code == 200 and "rpa_session=" in r.headers["set-cookie"]
    await c.post("/api/auth/logout")
    r = await c.post("/api/auth/login", json={"email": "ana@example.com", "password": GOOD})
    assert r.status_code == 202 and "set-cookie" not in r.headers
    assert (await c.get("/api/auth/me")).status_code == 401              # no session before the code
    challenge = r.json()["challenge"]
    r = await c.post("/api/auth/verify", json={"challenge": challenge, "code": "12345x"})
    assert r.status_code == 401 and "tries left" in r.json()["detail"]
    r = await c.post("/api/auth/resend", json={"challenge": challenge})
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    r = await c.post("/api/auth/verify", json={"challenge": challenge, "code": email.last_code()})
    assert r.status_code == 200 and (await c.get("/api/auth/me")).json()["email"] == "ana@example.com"


async def test_forgot_and_reset_over_http(web):
    c, email = web.client, web.email
    await web.auth.register("ana@example.com", GOOD)
    assert (await c.get("/api/auth/providers")).json()["password_reset"] is True
    for address in ("ana@example.com", "nobody@example.com"):            # the same answer for both
        r = await c.post("/api/auth/password/forgot", json={"email": address})
        assert r.status_code == 202 and r.json()["detail"].startswith("If an account uses that address")
    await emails_sent()
    assert len(email.sent) == 1
    r = await c.post("/api/auth/password/reset", json={"token": email.last_link_token(), "password": NEW})
    assert r.status_code == 200
    r = await c.post("/api/auth/password/reset", json={"token": email.last_link_token(), "password": NEW})
    assert r.status_code == 400


class PendingOAuth:
    """The MCP login page's pending /authorize request (the rest of the OAuth provider isn't needed here)."""
    async def pending(self, request_id):
        return PendingAuthorization(request_id=request_id, client_id="c1", client_name="Claude",
                                    redirect_uri="https://claude.ai/cb", redirect_uri_provided_explicitly=True,
                                    state=None, scopes=["tracer"], code_challenge="x", resource=None)


async def test_the_mcp_login_page_asks_for_the_code_too(web):
    """Without it, the connector's login page would be a way round the code."""
    app.dependency_overrides[get_oauth_provider] = lambda: PendingOAuth()
    await web.auth.register("ana@example.com", GOOD)
    c = web.client
    r = await c.post("/oauth/login", data={"request": "r1", "email": "ana@example.com", "password": GOOD})
    assert r.status_code == 200 and "Check your email" in r.text and "set-cookie" not in r.headers
    challenge = re.search(r'name=challenge value="([^"]+)"', r.text).group(1)
    r = await c.post("/oauth/verify", data={"request": "r1", "challenge": challenge, "code": "99999x"})
    assert r.status_code == 401 and "tries left" in r.text
    r = await c.post("/oauth/verify", data={"request": "r1", "challenge": challenge, "code": web.email.last_code()})
    assert r.status_code == 303 and r.headers["location"] == "/oauth/consent?request=r1"
    assert "rpa_session=" in r.headers["set-cookie"]


async def test_a_cross_site_form_cannot_log_the_browser_in(web):
    """Login CSRF: another site's form posting the attacker's own email + password to the MCP login page."""
    app.dependency_overrides[get_oauth_provider] = lambda: PendingOAuth()
    await web.auth.register("ana@example.com", GOOD)
    form = {"request": "r1", "email": "ana@example.com", "password": GOOD}
    r = await web.client.post("/oauth/login", data=form, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and "set-cookie" not in r.headers
    r = await web.client.post("/oauth/login", data=form, headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200 and "Check your email" in r.text


# ---------- 11 Dec 2026: guesses sent at once, codes used twice at once, connected apps after a reset ----------

class YieldingRedis(FakeRedis):
    """Like a real Redis client: every call gives the event loop a turn, so requests sent at once interleave.
    (Plain FakeRedis never yields, which would run "at once" requests one after another and hide a race.)"""

    def __getattribute__(self, name):
        method = super().__getattribute__(name)
        if name.startswith("_") or not callable(method):
            return method

        async def call(*args, **kwargs):
            await asyncio.sleep(0)
            return await method(*args, **kwargs)
        return call


async def test_guesses_sent_at_once_still_get_only_code_max_tries():
    """The try count is ONE Redis INCR before the compare: 20 guesses at the same moment can't all be checked."""
    email = FakeEmail()
    auth = service(email, YieldingRedis(), code_max_tries=5)
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    right = email.last_code()
    guesses = [f"{n:06d}" for n in range(21) if f"{n:06d}" != right][:20]
    results = await asyncio.gather(*(auth.verify_code(step.challenge, g) for g in guesses), return_exceptions=True)
    assert sum(isinstance(r, WrongCodeError) for r in results) == 4      # tries 1-4: "n tries left"
    assert all(isinstance(r, AuthError) for r in results)                 # the rest: over the limit, not compared
    with pytest.raises(AuthError, match="expired"):                       # and the challenge is gone
        await auth.verify_code(step.challenge, right)


async def test_the_right_code_sent_twice_at_once_gives_one_session():
    email = FakeEmail()
    auth = service(email, YieldingRedis())
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    code = email.last_code()
    results = await asyncio.gather(auth.verify_code(step.challenge, code), auth.verify_code(step.challenge, code),
                                   return_exceptions=True)
    assert sum(isinstance(r, tuple) for r in results) == 1
    assert sum(isinstance(r, AuthError) for r in results) == 1


async def test_a_new_code_gets_its_own_tries():
    email, clock = FakeEmail(), Clock()
    auth = service(email, clock=clock, code_max_tries=2)
    await account(auth)
    step = await auth.start_login("ana@example.com", GOOD, "ip")
    with pytest.raises(WrongCodeError, match="1 try left"):
        await auth.verify_code(step.challenge, "12345x")
    clock.now += 61
    await auth.resend_code(step.challenge)
    with pytest.raises(WrongCodeError, match="1 try left"):               # counted afresh
        await auth.verify_code(step.challenge, "12345x")
    await auth.verify_code(step.challenge, email.last_code())


async def test_a_reset_also_ends_the_apps_connected_over_mcp():
    from tests.unit.test_auth import FakeOAuth
    email = FakeEmail()
    auth = service(email)
    await account(auth)
    await auth.forgot_password("ana@example.com", "ip")
    await emails_sent()
    await auth.reset_password(email.last_link_token(), NEW)
    assert FakeOAuth.revoked == [USERS["ana@example.com"].id]
