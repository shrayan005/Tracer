"""Log in with Google (9 Dec 2026): the ID token checks, PKCE, linking accounts, and the browser's whole round trip
(start -> Google -> callback -> session) over HTTP with a fake Google. No network, no DB, no Redis."""

import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from argon2 import PasswordHasher

from app.dependencies import get_auth_service, get_google_login_service
from app.domain.errors import AuthError, ConflictError, ForbiddenError
from app.domain.schemas import GoogleIdentity
from app.integrations.google_oauth import GoogleOAuthClient, GoogleOAuthError, jwt_claims
from app.main import app
from app.services import auth_service as auth_module
from app.services.auth_service import AuthService, AuthSettings
from app.services.google_login_service import GoogleLoginService, pkce_challenge, safe_next, state_key
from tests.unit.test_auth import FakeOAuth

FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
GOOD = "correct horse battery"
NOW = 1_000_000.0
CLIENT_ID = "tracer.apps.googleusercontent.com"
REDIRECT = "http://localhost:5173/api/auth/google/callback"


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def getdel(self, key):
        return self.data.pop(key, None)

    async def set(self, key, value, ex=None):
        self.data[key] = value.encode() if isinstance(value, str) else value

    async def delete(self, key):
        return int(self.data.pop(key, None) is not None)

    async def expire(self, key, seconds):
        pass

    async def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    async def ttl(self, key):
        return 3600


USERS: list[SimpleNamespace] = []


class FakeUsers:
    def __init__(self, session):
        pass

    async def get(self, user_id):
        return next((u for u in USERS if u.id == user_id), None)

    async def get_by_email(self, email):
        return next((u for u in USERS if u.email == email.strip().lower()), None)

    async def get_by_google_sub(self, sub):
        return next((u for u in USERS if u.google_sub == sub), None)

    async def create(self, email, password_hash, display_name=None, google_sub=None):
        user = SimpleNamespace(id=len(USERS) + 1, email=email, password_hash=password_hash, google_sub=google_sub,
                               display_name=display_name, is_active=True)
        USERS.append(user)
        return user


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


@pytest.fixture(autouse=True)
def fake_users(monkeypatch):
    USERS.clear()
    monkeypatch.setattr(auth_module, "UserRepository", FakeUsers)
    monkeypatch.setattr(auth_module, "OAuthRepository", FakeOAuth)


def auth_service(redis, **settings) -> AuthService:
    return AuthService(fake_unit_of_work, redis, AuthSettings(**settings), hasher=FAST, clock=lambda: NOW)


def identity(sub="g-1", email="ana@gmail.com", verified=True, name="Ana") -> GoogleIdentity:
    return GoogleIdentity(sub=sub, email=email, email_verified=verified, name=name)


def jwt(claims: dict) -> str:
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


def claims(**over) -> dict:
    return {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "exp": NOW + 3600, "nonce": "n1",
            "sub": "g-1", "email": "ana@gmail.com", "email_verified": True, "name": "Ana"} | over


# ---------- the ID token (integrations/google_oauth.py) ----------

def google_client(handler=None) -> GoogleOAuthClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler or (lambda r: httpx.Response(500))))
    return GoogleOAuthClient(CLIENT_ID, "secret", http, clock=lambda: NOW)


def test_good_claims_become_an_identity():
    got = google_client().check_claims(claims(email_verified="true"), "n1")
    assert got == GoogleIdentity(sub="g-1", email="ana@gmail.com", email_verified=True, name="Ana")


@pytest.mark.parametrize("bad", [{"iss": "https://evil.example"}, {"aud": "another-app"}, {"exp": NOW - 3600},
                                 {"nonce": "n2"}, {"sub": ""}, {"email": None}])
def test_claims_that_dont_check_out_are_refused(bad):
    with pytest.raises(GoogleOAuthError):
        google_client().check_claims(claims(**bad), "n1")


def test_a_list_audience_must_include_our_client_id():
    assert google_client().check_claims(claims(aud=["x", CLIENT_ID]), "n1").sub == "g-1"


def test_jwt_claims_decodes_the_middle_part_and_refuses_garbage():
    assert jwt_claims(jwt({"sub": "g-1"})) == {"sub": "g-1"}
    for garbage in ["", "abc", "a.!!!.c", "a." + base64.urlsafe_b64encode(b"[1]").decode() + ".c"]:
        with pytest.raises(GoogleOAuthError):
            jwt_claims(garbage)


async def test_exchange_sends_the_secret_and_verifier_and_checks_the_token():
    seen = {}

    def handler(request: httpx.Request):
        seen.update(parse_qs(request.content.decode()))
        return httpx.Response(200, json={"id_token": jwt(claims()), "access_token": "unused"})

    got = await google_client(handler).exchange(code="c1", code_verifier="v1", redirect_uri=REDIRECT, nonce="n1")
    assert got.sub == "g-1"
    assert seen["code"] == ["c1"] and seen["code_verifier"] == ["v1"] and seen["client_secret"] == ["secret"]
    assert seen["redirect_uri"] == [REDIRECT] and seen["grant_type"] == ["authorization_code"]


async def test_exchange_refused_by_google_is_an_error():
    client = google_client(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(GoogleOAuthError):
        await client.exchange(code="c1", code_verifier="v1", redirect_uri=REDIRECT, nonce="n1")


def test_authorize_url_asks_for_a_code_with_pkce():
    url = urlparse(google_client().authorize_url(redirect_uri=REDIRECT, state="s1", code_challenge="ch", nonce="n1"))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "accounts.google.com"
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["code_challenge"] == "ch"
    assert (q["client_id"], q["state"], q["nonce"], q["redirect_uri"]) == (CLIENT_ID, "s1", "n1", REDIRECT)
    assert "openid" in q["scope"] and "email" in q["scope"]


# ---------- PKCE and the redirect after login ----------

def test_pkce_challenge_matches_rfc_7636():
    assert pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


@pytest.mark.parametrize("path, expected", [
    ("/app/topics/3", "/app/topics/3"), ("/app?x=1", "/app?x=1"), (None, "/app"), ("", "/app"),
    ("https://evil.example", "/app"), ("//evil.example", "/app"), ("/\\evil.example", "/app"),
    ("/app\r\nSet-Cookie: x", "/app"), ("app", "/app")])
def test_safe_next_stays_on_this_site(path, expected):
    assert safe_next(path) == expected


# ---------- accounts (AuthService.login_with_google) ----------

async def test_a_new_google_user_gets_an_account_without_a_password():
    auth = auth_service(FakeRedis())
    token, user = await auth.login_with_google(identity(email="Ana@Gmail.com"), "1.2.3.4")
    assert user.email == "ana@gmail.com" and user.display_name == "Ana"
    assert USERS[0].password_hash is None and USERS[0].google_sub == "g-1"
    assert await auth.user_id_for(token) == user.id
    _, again = await auth.login_with_google(identity(email="new@gmail.com"), "1.2.3.4")   # found by sub
    assert again.id == user.id and len(USERS) == 1


async def test_linking_an_email_account_removes_its_unproven_password_and_sessions():
    redis = FakeRedis()
    auth = AuthService(fake_unit_of_work, redis, AuthSettings(), hasher=FAST, clock=lambda: clock[0])
    clock = [NOW]
    await auth.register("ana@gmail.com", GOOD, client_ip="9.9.9.9")      # maybe Ana, maybe someone using her email
    old_token, _ = await auth.login("ana@gmail.com", GOOD, "9.9.9.9")
    clock[0] = NOW + 10
    token, user = await auth.login_with_google(identity(), "1.2.3.4")
    assert USERS[0].google_sub == "g-1" and USERS[0].password_hash is None and len(USERS) == 1
    assert await auth.user_id_for(old_token) is None                    # the password's session is over
    assert await auth.user_id_for(token) == user.id                     # the Google one works
    with pytest.raises(AuthError):
        await auth.login("ana@gmail.com", GOOD, "9.9.9.9")              # and the password no longer does


async def test_google_login_refusals():
    auth = auth_service(FakeRedis())
    with pytest.raises(AuthError):
        await auth.login_with_google(identity(verified=False), "1.2.3.4")
    with pytest.raises(ForbiddenError):
        await auth_service(FakeRedis(), registration_open=False).login_with_google(identity(), "1.2.3.4")
    await auth.login_with_google(identity(sub="g-1"), "1.2.3.4")
    with pytest.raises(ConflictError):                                  # same email, another Google account
        await auth.login_with_google(identity(sub="g-2"), "1.2.3.4")
    USERS[0].is_active = False
    with pytest.raises(AuthError):
        await auth.login_with_google(identity(sub="g-1"), "1.2.3.4")


async def test_closed_registration_still_lets_existing_accounts_in():
    redis = FakeRedis()
    await auth_service(redis).register("ana@gmail.com", GOOD)           # the admin's CLI
    _, user = await auth_service(redis, registration_open=False).login_with_google(identity(), "1.2.3.4")
    assert user.id == USERS[0].id


# ---------- the round trip over HTTP ----------

class FakeGoogle:
    """Google's side: the authorize URL carries the state back; the code 'good' gives `identity`."""

    def __init__(self, who: GoogleIdentity | None = None):
        self.who = who or identity()
        self.exchanges = []

    def authorize_url(self, *, redirect_uri, state, code_challenge, nonce):
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}&code_challenge={code_challenge}"

    async def exchange(self, *, code, code_verifier, redirect_uri, nonce):
        self.exchanges.append((code, code_verifier, redirect_uri, nonce))
        if code != "good":
            raise GoogleOAuthError("invalid_grant")
        return self.who


@pytest.fixture
async def web():
    redis, google = FakeRedis(), FakeGoogle()
    auth = auth_service(redis)
    service = GoogleLoginService(google, auth, redis, REDIRECT)
    app.dependency_overrides[get_auth_service] = lambda: auth
    app.dependency_overrides[get_google_login_service] = lambda: service
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield SimpleNamespace(client=c, google=google, service=service, redis=redis)
    app.dependency_overrides.clear()


async def start(client, next_path="/app/topics/3") -> str:
    r = await client.get("/api/auth/google/start", params={"next": next_path})
    assert r.status_code == 302 and r.headers["location"].startswith("https://accounts.google.com/")
    cookie = r.headers["set-cookie"].lower()
    assert "rpa_google_state=" in cookie and "httponly" in cookie and "path=/api/auth/google" in cookie
    return parse_qs(urlparse(r.headers["location"]).query)["state"][0]


async def test_the_whole_round_trip_logs_the_browser_in(web):
    assert (await web.client.get("/api/auth/providers")).json() == {"google": True, "registration_open": True,
                                                                       "password_reset": False}
    r = await web.client.get("/api/auth/google/start", params={"next": "/app/topics/3"})
    sent = parse_qs(urlparse(r.headers["location"]).query)
    state, challenge = sent["state"][0], sent["code_challenge"][0]
    r = await web.client.get("/api/auth/google/callback", params={"code": "good", "state": state})
    assert r.status_code == 302 and r.headers["location"] == "/app/topics/3"
    assert "rpa_session=" in r.headers.get("set-cookie", "") and r.headers["cache-control"] == "no-store"
    assert (await web.client.get("/api/auth/me")).json()["email"] == "ana@gmail.com"
    _, verifier, redirect_uri, _ = web.google.exchanges[0]
    assert redirect_uri == REDIRECT and pkce_challenge(verifier) == challenge    # the verifier fits the challenge
    # the state is used once: a replay goes back to the login page
    r = await web.client.get("/api/auth/google/callback", params={"code": "good", "state": state})
    assert r.headers["location"] == "/login?error=expired"


async def test_the_callback_needs_this_browsers_cookie(web):
    state = await start(web.client)
    web.client.cookies.clear()                                         # another browser: the attacker's link
    r = await web.client.get("/api/auth/google/callback", params={"code": "good", "state": state})
    assert r.headers["location"] == "/login?error=expired" and web.google.exchanges == []
    assert (await web.client.get("/api/auth/me")).status_code == 401


@pytest.mark.parametrize("params, expected", [
    ({"error": "access_denied"}, "cancelled"), ({"code": "bad"}, "failed"), ({}, "failed")])
async def test_callback_failures_go_back_to_the_login_page_with_a_code(web, params, expected):
    state = await start(web.client)
    r = await web.client.get("/api/auth/google/callback", params={"state": state} | params)
    assert r.status_code == 302 and r.headers["location"] == f"/login?error={expected}"
    assert state_key(state) not in web.redis.data                       # the state is gone either way


async def test_a_redirect_elsewhere_is_never_followed(web):
    state = await start(web.client, next_path="//evil.example/steal")
    r = await web.client.get("/api/auth/google/callback", params={"code": "good", "state": state})
    assert r.headers["location"] == "/app"


async def test_without_google_settings_the_button_is_off(web):
    web.service.google = None
    assert (await web.client.get("/api/auth/providers")).json()["google"] is False
    r = await web.client.get("/api/auth/google/start")
    assert r.status_code == 302 and r.headers["location"] == "/login?error=not_configured"


async def test_an_unverified_google_email_is_refused(web):
    web.google.who = identity(verified=False)
    state = await start(web.client)
    r = await web.client.get("/api/auth/google/callback", params={"code": "good", "state": state})
    assert r.headers["location"] == "/login?error=unverified" and USERS == []
