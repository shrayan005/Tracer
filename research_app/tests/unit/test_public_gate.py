"""The public door (3 Dec 2026): through a tunnel (Host = the public name) only MCP + the OAuth login answer, the
MCP host check lets the public name in, and the connected-apps API. No database, no Redis, no network."""

from datetime import datetime, timezone

import httpx
import pytest
from starlette.responses import PlainTextResponse

from app.dependencies import get_oauth_provider, require_user_id
from app.domain.errors import NotFoundError
from app.main import app as web_app
from app.mcp_server import build_http_app, host_check
from app.presentation.public_gate import REGISTRATIONS_PER_HOUR, PublicGate, host_name, is_public_path
from tests.unit.test_mcp_http import FakeOAuth, SeenResearch, make_services

PUBLIC = "https://abc.ngrok-free.app"
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("host, name", [
    ("abc.ngrok-free.app", "abc.ngrok-free.app"), ("abc.ngrok-free.app:443", "abc.ngrok-free.app"),
    ("LOCALHOST:8010", "localhost"), ("127.0.0.1", "127.0.0.1"), ("[::1]:8010", "::1"), ("", "")])
def test_host_name(host, name):
    assert host_name(host) == name


@pytest.mark.parametrize("path, public", [
    ("/mcp", True), ("/authorize", True), ("/token", True), ("/register", True), ("/revoke", True),
    ("/.well-known/oauth-authorization-server", True), ("/.well-known/oauth-protected-resource/mcp", True),
    ("/oauth/consent", True), ("/oauth/login", True),
    ("/api/auth/me", False), ("/api/topics", False), ("/docs", False), ("/openapi.json", False), ("/", False),
    ("/mcpx", False), ("/tokenize", False), ("/.well-known/security.txt", False)])
def test_only_mcp_and_oauth_paths_are_public(path, public):
    assert is_public_path(path) is public


async def test_through_the_tunnel_the_web_api_is_not_there():
    """The real web app: from this machine /api/... answers as before; via the public name it doesn't exist."""
    web_app.dependency_overrides[require_user_id] = lambda: 1
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app), base_url=PUBLIC) as h:
            for path in ("/api/auth/me", "/api/topics", "/docs", "/openapi.json", "/api/connected-apps"):
                r = await h.get(path)
                assert r.status_code == 404 and r.text == "Not found", path
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app), base_url="http://localhost:8010") as h:
            assert (await h.get("/openapi.json")).status_code == 200
    finally:
        web_app.dependency_overrides.clear()


async def test_a_deployed_domain_in_public_hosts_gets_the_whole_app():
    """deploy/ (9 Dec 2026): behind nginx on a VM the Host is the domain; without PUBLIC_HOSTS every page 404s."""
    async def ok(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)
    gate = PublicGate(ok, full_hosts=frozenset({"trace.example.org"}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gate), base_url="https://trace.example.org") as h:
        assert [(await h.get(p)).status_code for p in ("/docs", "/api/topics", "/mcp")] == [200, 200, 200]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gate), base_url=PUBLIC) as h:
        assert (await h.get("/docs")).status_code == 404                # any other name: still only MCP + OAuth


class FakeRedis:
    def __init__(self):
        self.counts: dict[str, int] = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, seconds):
        pass


async def test_public_app_registrations_are_limited_per_ip():
    async def ok(scope, receive, send):
        await PlainTextResponse("registered", status_code=201)(scope, receive, send)
    redis = FakeRedis()
    gate = PublicGate(ok, redis_factory=lambda: redis)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gate), base_url=PUBLIC) as h:
        codes = [(await h.post("/register", json={})).status_code for _ in range(REGISTRATIONS_PER_HOUR + 1)]
    assert codes == [201] * REGISTRATIONS_PER_HOUR + [429]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gate), base_url="http://localhost:8010") as h:
        assert (await h.post("/register", json={})).status_code == 201      # from this machine: no limit


def test_host_check_adds_the_public_name_only_when_there_is_one():
    local = host_check("http://localhost:8010")
    assert local.allowed_hosts == ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    public = host_check(PUBLIC)
    assert "abc.ngrok-free.app" in public.allowed_hosts and PUBLIC in public.allowed_origins


async def test_mcp_answers_on_the_public_name_and_points_clients_there():
    mcp_app, server = build_http_app(FakeOAuth(), lambda: make_services(SeenResearch()), base_url=PUBLIC)
    async with server.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=PublicGate(mcp_app)), base_url=PUBLIC) as h:
            meta = await h.get("/.well-known/oauth-protected-resource/mcp")
            r = await h.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
                headers={"Authorization": "Bearer tro_alice", "Accept": "application/json, text/event-stream"})
            evil = await h.post("/mcp", json={}, headers={"Host": "evil.example",
                                                           "Authorization": "Bearer tro_alice"})
    assert meta.json()["resource"] == PUBLIC + "/mcp"            # the client checks this matches the URL it used
    assert r.status_code == 200                                  # the public name passes the host check
    assert evil.status_code == 421                               # any other name: the MCP host check refuses


# ---------- the connected-apps API ----------

class FakeProvider:
    def __init__(self):
        self.apps = {1: [("c-claude", "Claude", NOW, NOW)], 2: [("c-bob", "Bob's app", NOW, NOW)]}

    async def connected_apps(self, user_id):
        return self.apps.get(user_id, [])

    async def disconnect(self, user_id, client_id):
        before = self.apps.get(user_id, [])
        self.apps[user_id] = [a for a in before if a[0] != client_id]
        if len(before) == len(self.apps[user_id]):
            raise NotFoundError(f"no app {client_id} is connected to this user")
        return 2


@pytest.fixture
async def apps_client():
    provider = FakeProvider()
    web_app.dependency_overrides.update({require_user_id: lambda: 1, get_oauth_provider: lambda: provider})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app), base_url="http://test") as c:
        c.provider = provider
        yield c
    web_app.dependency_overrides.clear()


async def test_lists_only_my_apps_and_disconnects_one(apps_client):
    r = await apps_client.get("/api/connected-apps")
    assert r.status_code == 200
    assert [(a["client_id"], a["name"]) for a in r.json()] == [("c-claude", "Claude")]
    assert (await apps_client.delete("/api/connected-apps/c-claude")).status_code == 204
    assert (await apps_client.get("/api/connected-apps")).json() == []


async def test_someone_elses_app_is_not_found(apps_client):
    assert (await apps_client.delete("/api/connected-apps/c-bob")).status_code == 404
    assert apps_client.provider.apps[2]                           # Bob's app still connected
