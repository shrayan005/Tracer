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
