"""Tracer's MCP over streamable HTTP (3 Dec 2026): the real HTTP app (SDK auth middleware, session manager,
DNS-rebinding check) driven in memory by the SDK's own client, both protocol eras (initialize handshake and the
2026-07-28 per-request wire). Fake services and a fake OAuth provider that knows two access tokens: no database,
no LLM, no network. The whole OAuth login is tested in tests/integration/test_mcp_oauth.py."""

from contextlib import asynccontextmanager

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.integrations.llm.run_context import current_user_id
from app.mcp_server import TOKEN_SCOPE, Services, build_http_app
from app.services.oauth_provider import TracerAccessToken
from tests.unit.test_mcp_server import FakeAsking, FakeJobs, FakeResearch, job

URL = "http://localhost:8010/mcp"
TOKENS = {"tro_alice": ("claude-code", 1), "tro_bob": ("cursor", 2)}     # access token -> (client id, user id)


class FakeOAuth:
    """Only what /mcp needs from TracerOAuthProvider: the SDK calls load_access_token on every request."""
    async def load_access_token(self, token):
        if token not in TOKENS:
            return None
        client_id, user_id = TOKENS[token]
        return TracerAccessToken(token=token, client_id=client_id, scopes=[TOKEN_SCOPE], subject=str(user_id),
                                 grant_id=f"grant-{user_id}")


class SeenResearch(FakeResearch):
    """Records which user each list_topics ran for, and the user LLM calls would be billed to."""
    def __init__(self):
        self.seen = []

    async def topics(self, user_id, limit):
        self.seen.append((user_id, current_user_id()))
        return await super().topics(user_id, limit)


def make_services(research):
    from app.mcp_server import token_user_id
    return Services(jobs=FakeJobs([job()]), research=research, asking=FakeAsking(), user_id=token_user_id,
                    render_report=lambda r: "# Report")


@asynccontextmanager
async def running(research):
    """The HTTP app with its session manager running (what the FastAPI lifespan does in app.main)."""
    app, server = build_http_app(FakeOAuth(), lambda: make_services(research))
    async with server.session_manager.run():
        yield app


def http(app, token=None, host="localhost:8010"):
    headers = {"Host": host} | ({"Authorization": f"Bearer {token}"} if token else {})
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers, timeout=10)


async def list_topics_as(app, token, mode):
    async with http(app, token) as h:
        async with Client(streamable_http_client(URL, http_client=h), mode=mode) as client:
            result = await client.call_tool("list_topics", {})
            return result.content[0].text


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_each_token_acts_as_its_own_user(mode):
    research = SeenResearch()
    async with running(research) as app:
        assert "topic 9196" in await list_topics_as(app, "tro_alice", mode)
        assert "topic 9196" in await list_topics_as(app, "tro_bob", mode)
    # the tool saw the token's user, and LLM calls inside would count toward that user's budget
    assert research.seen == [(1, 1), (2, 2)]


async def raw_initialize(app, token=None, host="localhost:8010"):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    async with http(app, token, host) as h:
        return await h.post(URL, json=body, headers={"Accept": "application/json, text/event-stream"})


@pytest.mark.parametrize("token", [None, "tro_unknown", "not-even-ours"])
async def test_no_valid_token_no_mcp(token):
    async with running(SeenResearch()) as app:
        response = await raw_initialize(app, token)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")     # tells the client HOW to authenticate


async def test_a_session_belongs_to_the_token_that_opened_it():
    async with running(SeenResearch()) as app:
        opened = await raw_initialize(app, "tro_alice")
        assert opened.status_code == 200
        session_id = opened.headers["mcp-session-id"]
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        headers = {"Accept": "application/json, text/event-stream", "Mcp-Session-Id": session_id,
                   "MCP-Protocol-Version": "2025-06-18"}
        async with http(app, "tro_bob") as h:                  # Bob found Alice's session id somewhere
            stolen = await h.post(URL, json=call, headers=headers)
        async with http(app, "tro_alice") as h:
            own = await h.post(URL, json=call, headers=headers)
    assert stolen.status_code == 404                           # answered as if the session did not exist
    assert own.status_code == 200 and "list_topics" in own.text


async def test_other_hosts_are_refused_dns_rebinding():
    """A web page on evil.example whose DNS points at 127.0.0.1 would send Host: evil.example."""
    async with running(SeenResearch()) as app:
        response = await raw_initialize(app, "tro_alice", host="evil.example:8010")
    assert response.status_code in (400, 403, 421)


async def test_the_web_app_serves_mcp_at_slash_mcp():
    from app.main import create_app
    app = create_app()
    assert any(getattr(r, "path", None) == "/mcp" for r in app.routes)
    assert app.state.mcp.name == "tracer"
