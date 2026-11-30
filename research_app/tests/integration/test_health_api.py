"""API test: the real app with real Postgres + Redis, but a fake LLM (no tokens spent)."""

import pytest
import redis.asyncio as aioredis
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.dependencies import get_health_service
from app.domain.errors import ProviderRejected
from app.integrations.llm.gateway import LlmGateway
from app.main import app
from app.services.health_service import HealthService
from tests.fakes import FakeProvider

pytestmark = pytest.mark.integration


async def no_sleep(_seconds):
    pass


def override_with(provider):
    """
    Build a HealthService with fresh connections for this test, and close them afterwards.
    Async connections belong to one event loop; TestClient runs the app in its own loop,
    so we create them inside the request (an async generator dependency) and close them after.
    """
    async def dependency():
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        redis_client = aioredis.Redis.from_url(get_settings().redis_url)
        gateway = LlmGateway([provider] if provider else [], sleep=no_sleep)
        try:
            yield HealthService(async_sessionmaker(engine, expire_on_commit=False), redis_client, gateway)
        finally:
            await redis_client.aclose()
            await engine.dispose()
    return dependency


def test_health_ok_and_never_deep_over_http():
    provider = FakeProvider("fake", [ProviderRejected("fake", "bad key sk-secret", status=401)])
    app.dependency_overrides[get_health_service] = override_with(provider)
    try:
        response = TestClient(app).get("/api/health?deep=true")       # ?deep is ignored: no LLM call
    finally:
        app.dependency_overrides.clear()
    body = response.json()
    assert response.status_code == 200, body
    assert body["status"] == "ok" and provider.calls == 0
    assert {c["name"]: (c["ok"], c["detail"]) for c in body["components"]} == {
        "database": (True, "ok"), "redis": (True, "ok"), "llm": (True, "ok")}


def test_health_degraded_shows_no_error_text():
    app.dependency_overrides[get_health_service] = override_with(None)    # no LLM provider configured
    try:
        response = TestClient(app).get("/api/health")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded" and "API keys" not in response.text
    assert {c["name"]: c["detail"] for c in body["components"]}["llm"] == "down"
