"""The public health check: ok/down only, never deep. Fakes: no database, Redis or LLM."""

from types import SimpleNamespace

from app.services.health_service import HealthService


class BrokenSession:
    async def __aenter__(self):
        raise ConnectionError("could not connect to postgres://admin:hunter2@10.0.0.5:5433")

    async def __aexit__(self, *exc):
        return False


class FakeRedis:
    async def ping(self):
        return True


class FakeGateway:
    provider_names = ["groq"]

    def __init__(self):
        self.calls = 0

    async def complete(self, *args, **kwargs):
        self.calls += 1
        return SimpleNamespace(provider="groq", latency_s=0.1)


async def test_public_health_says_only_ok_or_down_and_never_calls_the_llm():
    gateway = FakeGateway()
    report = await HealthService(BrokenSession, FakeRedis(), gateway).public()
    assert report.status == "degraded" and gateway.calls == 0
    assert {c.name: (c.ok, c.detail) for c in report.components} == {
        "database": (False, "down"), "redis": (True, "ok"), "llm": (True, "ok")}
    assert "hunter2" not in report.model_dump_json()


async def test_the_cli_check_keeps_the_details():
    gateway = FakeGateway()
    report = await HealthService(BrokenSession, FakeRedis(), gateway).check(deep=True)
    assert "ConnectionError" in report.components[0].detail and gateway.calls == 1
