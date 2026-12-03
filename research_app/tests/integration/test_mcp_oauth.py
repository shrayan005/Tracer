"""
OAuth for MCP clients, end to end (3 Dec 2026), against the real Postgres + Redis and the real web app:
the SDK's own OAuth client discovers, registers, sends a (simulated) browser through /authorize, our login and
"Allow?" page, swaps the code (with PKCE) for tokens and calls an MCP tool. Then: refresh rotation, theft
detection, revocation, CSRF and deny.
Run: python -m pytest -m integration tests/integration/test_mcp_oauth.py
"""

import re
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from pydantic import AnyUrl
from sqlalchemy import delete, func, select

from app.dependencies import close_resources, get_auth_service, get_oauth_provider
from app.repositories.models import OAuthClient, OAuthToken as OAuthTokenRow, User
from app.repositories.session import session_scope
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.integration

BASE = "http://localhost:8010"
URL = BASE + "/mcp"
EMAIL = "oauth-flow-test@example.invalid"
PASSWORD = "correct horse battery"
CALLBACK = "http://localhost:3999/callback"
APP_NAME = "OAuth flow test"


@pytest.fixture(autouse=True)
def local_address(monkeypatch):
    """These tests talk to http://localhost:8010, whatever PUBLIC_BASE_URL .env names (e.g. an ngrok tunnel):
    a client refuses a server whose metadata names another address."""
    from app.config import get_settings
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class MemoryStorage:
    """Where the client keeps its registration and tokens (Claude Code keeps them in its own config)."""
    def __init__(self):
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client_info):
        self.client = client_info


class Browser:
    """The user's browser: follows our redirects by hand, logs in, clicks a button, and stops at the app's
    callback (a real browser would hand that URL to the app's little local web server)."""
    def __init__(self, app):
        self.http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE)
        self.callback: dict[str, str] | None = None
        self.pages: list[str] = []

    async def open_consent(self, authorize_url: str) -> tuple[str, str]:
        """(request id, consent page) after /authorize and, if needed, the login form."""
        r = await self.http.get(authorize_url)
        assert r.status_code == 302, r.text
        consent_url = r.headers["location"]
        request_id = parse_qs(urlparse(consent_url).query)["request"][0]
        r = await self.http.get(consent_url)
        self.pages.append(r.text)
        if "Log in to Tracer" in r.text:
            r = await self.http.post("/oauth/login", data={"request": request_id, "email": EMAIL,
                                                           "password": PASSWORD})
            assert r.status_code == 303
            r = await self.http.get(consent_url)
        assert "Allow" in r.text and APP_NAME in r.text
        assert r.headers["x-frame-options"] == "DENY"          # can't be framed (clickjacking)
        return request_id, r.text

    async def decide(self, request_id: str, page: str, decision: str, csrf: str | None = None):
        csrf = csrf or re.search(r'name=csrf value="([0-9a-f]+)"', page).group(1)
        return await self.http.post("/oauth/consent", data={"request": request_id, "csrf": csrf,
                                                            "decision": decision})

    async def allow(self, authorize_url: str) -> None:
        request_id, page = await self.open_consent(authorize_url)
        r = await self.decide(request_id, page, "allow")
        assert r.status_code == 303 and r.headers["location"].startswith(CALLBACK)
        self.callback = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}

    async def callback_result(self) -> AuthorizationCodeResult:
        return AuthorizationCodeResult(code=self.callback["code"], state=self.callback.get("state"),
                                       iss=self.callback.get("iss"))


def oauth_client(browser: Browser, storage: MemoryStorage) -> OAuthClientProvider:
    return OAuthClientProvider(
        server_url=URL, storage=storage, redirect_handler=browser.allow, callback_handler=browser.callback_result,
        client_metadata=OAuthClientMetadata(client_name=APP_NAME, redirect_uris=[AnyUrl(CALLBACK)],
                                            grant_types=["authorization_code", "refresh_token"],
                                            response_types=["code"], token_endpoint_auth_method="none"))


@asynccontextmanager
async def tracer():
    """The real web app with a test user who has a password, cleaned up afterwards."""
    from app.main import create_app
    auth = get_auth_service()
    async with session_scope() as s:
        await s.execute(delete(User).where(User.email == EMAIL))
        await UserRepository(s).create(EMAIL, await auth.hash_password(PASSWORD))
    app = create_app()
    try:
        async with app.state.mcp.session_manager.run():
            yield app
    finally:
        async with session_scope() as s:
            await s.execute(delete(User).where(User.email == EMAIL))          # tokens go with it (cascade)
            await s.execute(delete(OAuthClient).where(OAuthClient.client_name == APP_NAME))
        await close_resources()


async def call_list_topics(app, auth) -> str:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), auth=auth, timeout=30) as h:
        async with Client(streamable_http_client(URL, http_client=h)) as client:
            return (await client.call_tool("list_topics", {})).content[0].text


async def mcp_status(app, bearer: str) -> int:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE) as h:
        r = await h.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json, text/event-stream"})
        return r.status_code


async def refresh(app, storage: MemoryStorage, refresh_token: str) -> httpx2.Response:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE) as h:
        return await h.post("/token", data={"grant_type": "refresh_token", "refresh_token": refresh_token,
                                            "client_id": storage.client.client_id})


async def test_login_allow_tokens_tool_refresh_theft_and_revoke():
    async with tracer() as app:
        # no token: 401 that tells the client where to start (RFC 9728 discovery)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE) as h:
            r = await h.post("/mcp", json={})
        assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]

        # the whole flow, driven by the SDK's OAuth client: discovery, /register, browser, /token, the tool
        browser, storage = Browser(app), MemoryStorage()
        text = await call_list_topics(app, oauth_client(browser, storage))
        assert "No topics yet" in text                          # it ran as the NEW test user, not the local user
        assert browser.callback["iss"] == BASE                  # RFC 9207: who issued the code
        assert any("Log in to Tracer" in p for p in browser.pages)
        first = storage.tokens
        assert first.access_token.startswith("tro_") and first.refresh_token.startswith("trr_")
        async with session_scope() as s:                        # stored as hashes only
            hashes = set(await s.scalars(select(OAuthTokenRow.token_hash)))
        assert first.access_token not in hashes and first.refresh_token not in hashes

        # the code worked once; replaying it fails (one-time)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE) as h:
            r = await h.post("/token", data={"grant_type": "authorization_code", "code": browser.callback["code"],
                                             "redirect_uri": CALLBACK, "client_id": storage.client.client_id,
                                             "code_verifier": "x" * 43})
        assert r.status_code == 400

        # refresh: a new pair, and the old access token stops (rotation)
        r = await refresh(app, storage, first.refresh_token)
        assert r.status_code == 200, r.text
        second = OAuthToken.model_validate(r.json())
        assert await mcp_status(app, first.access_token) == 401
        assert await mcp_status(app, second.access_token) == 200

        # someone replays the OLD refresh token (a copy): refused, AND the whole grant stops (theft detection)
        r = await refresh(app, storage, first.refresh_token)
        assert r.status_code == 400
        assert await mcp_status(app, second.access_token) == 401
        assert (await refresh(app, storage, second.refresh_token)).status_code == 400

        # log in again (the browser still has the web session: no password this time), then disconnect the app
        storage.tokens = None
        browser.pages.clear()
        assert "No topics yet" in await call_list_topics(app, oauth_client(browser, storage))
        assert not any("Log in to Tracer" in p for p in browser.pages)
        async with session_scope() as s:
            user_id = (await UserRepository(s).get_by_email(EMAIL)).id
        oauth = get_oauth_provider()
        assert [a[1] for a in await oauth.connected_apps(user_id)] == [APP_NAME]
        await oauth.disconnect(user_id, storage.client.client_id)
        assert await mcp_status(app, storage.tokens.access_token) == 401
        assert await oauth.connected_apps(user_id) == []


async def test_consent_page_refuses_forged_forms_and_handles_deny():
    async with tracer() as app:
        browser, storage = Browser(app), MemoryStorage()
        seen = {}

        async def stop_at_consent(authorize_url):          # a client whose user will NOT just click Allow
            seen["request"], seen["page"] = await browser.open_consent(authorize_url)
            seen["authorize_url"] = authorize_url
            raise RuntimeError("stop here")

        client = oauth_client(browser, storage)
        client.context.redirect_handler = stop_at_consent
        with pytest.raises(Exception):
            await call_list_topics(app, client)

        # another site posting the form doesn't know the CSRF value (it can't read our cookie): refused
        r = await browser.decide(seen["request"], seen["page"], "allow", csrf="0" * 64)
        assert r.status_code == 403 and "location" not in r.headers
        # the real form, Deny: back to the app with access_denied, and no code
        r = await browser.decide(seen["request"], seen["page"], "deny")
        query = parse_qs(urlparse(r.headers["location"]).query)
        assert r.status_code == 303 and query["error"] == ["access_denied"] and "code" not in query
        # the request is used up: clicking again shows "expired"
        r = await browser.decide(seen["request"], seen["page"], "allow")
        assert r.status_code == 400 and "expired" in r.text
        async with session_scope() as s:
            issued = await s.scalar(select(func.count()).select_from(OAuthTokenRow).join(User)
                                    .where(User.email == EMAIL))
        assert issued == 0
