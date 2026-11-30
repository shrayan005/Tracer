"""Background jobs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


# ---------- Background jobs (step 7.1) ----------

JobKind = Literal["research", "analyze", "index", "upload", "draft"]
JobStatus = Literal["queued", "running", "done", "failed"]


class JobProgress(BaseModel):
    at: str                          # ISO time
    message: str


class JobInfo(BaseModel):
    """What a user sees about one of their jobs (CLI now, API in 7.2)."""
    id: int
    kind: JobKind
    params: dict
    status: JobStatus
    progress: list[JobProgress] = Field(default_factory=list)
    topic_id: int | None = None
    error: str | None = None
    retry_of: int | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    tokens: int = 0                  # every LLM call the job made (llm_calls.run_id = the job id)
    cost_usd: float = 0.0
