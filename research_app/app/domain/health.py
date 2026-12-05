"""Health check results."""

from typing import Literal

from pydantic import BaseModel


# ---------- Health ----------

class ComponentHealth(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    components: list[ComponentHealth]


class ProviderStatus(BaseModel):
    """One LLM provider as the circuit breaker sees it (GET /api/llm/status). No provider error text."""
    provider: str
    model: str
    state: Literal["ok", "blocked"]
    kind: Literal["minute", "day", "dead", "busy"] | None = None
    seconds_left: int = 0
    until: str | None = None          # ISO time (UTC) the block ends
    message: str                      # e.g. "gemini: daily limit reached, free again in about 42 min"
