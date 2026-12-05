"""Health controller: HTTP in, service call, HTTP out. No business logic here."""

from fastapi import APIRouter, Depends, Response, status

from app.dependencies import get_health_service, require_user_id
from app.domain.schemas import HealthReport, ProviderStatus
from app.services.health_service import HealthService

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthReport)
async def health(response: Response, service: HealthService = Depends(get_health_service)) -> HealthReport:
    """Is the database, Redis and an LLM provider configured and up? Only ok/down per component (no error
    text), and never a real LLM call: this endpoint needs no login. The deep check with details is
    admin-only, on the server: `python -m app.cli health --deep`.

    `async def`: runs on the event loop. Safe because everything below it awaits
    (no blocking calls), so other requests keep being served while we wait.
    """
    report = await service.public()
    if report.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report


@router.get("/llm/status", response_model=list[ProviderStatus])
async def llm_status(service: HealthService = Depends(get_health_service),
                     _user_id: int = Depends(require_user_id)) -> list[ProviderStatus]:
    """Each LLM provider: ok, or blocked by the circuit breaker (a daily limit, a per-minute limit, a rejected
    key or model) and when it is free again. Login needed; no provider error text. Reads Redis only (no LLM
    call), so polling it costs nothing."""
    return await service.providers()
