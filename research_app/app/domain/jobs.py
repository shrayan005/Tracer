"""Background jobs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


# ---------- Background jobs (step 7.1) ----------

JobKind = Literal["research", "analyze", "index", "upload", "draft", "ideas"]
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


# ---------- Job timeline (tracing, 1 Dec 2026) ----------

class TimelineSpan(BaseModel):
    """One timed piece of work inside a job (an OpenTelemetry span, saved in job_spans)."""
    span_id: str
    parent_id: str | None = None     # None = the job itself (the root)
    name: str                        # e.g. "screening", "llm screen", "groq #2", "wait: retry backoff"
    kind: str                        # job / stage / llm / attempt / http / embed / wait / queue
    start_ms: int                    # from the start of the job
    duration_ms: int
    status: Literal["ok", "error"] = "ok"
    attrs: dict = Field(default_factory=dict)   # provider, tokens, query, papers, error, ...


class TimeShare(BaseModel):
    label: str
    ms: int
    count: int = 1


class TimelineSummary(BaseModel):
    """Where a job's time went. Spans run at the same time (parallel searches, two LLM calls at once), so the
    *_ms totals are the UNION of their intervals: "seconds with at least one X going on", never more than
    total_ms."""
    total_ms: int
    llm_ms: int                      # at least one LLM provider call in flight (waits between retries not included)
    http_ms: int                     # at least one search / lookup / download in flight
    embed_ms: int                    # at least one embedding batch in flight
    wait_ms: int                     # sleeping because a provider asked us to (rate limits, backoff, pacing)
    queue_ms: int                    # waiting for a free slot of our own concurrency limits
    other_ms: int                    # none of the above (our own code, the database, parsing PDFs, ...)
    llm_calls: int
    llm_attempts: int
    failed_attempts: int
    stages: list[TimeShare]          # the pipeline steps, in order
    waits: list[TimeShare]           # wait reasons, longest first (summed, not unioned)
    slowest: list[TimelineSpan]      # the longest single pieces of work


class JobTimeline(BaseModel):
    job_id: int
    kind: str
    status: str
    summary: TimelineSummary | None = None   # None = no spans saved (tracing off, or a job from before it)
    spans: list[TimelineSpan] = Field(default_factory=list)
