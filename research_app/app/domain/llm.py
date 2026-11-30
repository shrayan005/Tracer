"""LLM calls: results, per-attempt records, per-job usage and traces."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


# ---------- LLM ----------

class LlmResult(BaseModel):
    """What the LLM gateway returns for one successful call."""
    text: str
    provider: str
    model: str
    finish_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0          # visible answer
    thinking_tokens: int = 0        # hidden reasoning (billed as output)
    latency_s: float = 0.0
    cost_usd: float | None = None   # None when the price is unknown
    attempts: int = 1               # total attempts across retries and fallbacks


class LlmCallRecord(BaseModel):
    """One attempt against one provider, successful or not. Saved to the llm_calls table."""
    purpose: str
    provider: str
    model: str
    status: Literal["ok", "error"]
    attempt: int
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    latency_ms: int = 0
    cost_usd: float | None = None
    error: str | None = None
    run_id: int | None = None
    user_id: int | None = None          # whose budget it counts against (7.4); None = admin / evals
    created_at: datetime = Field(default_factory=datetime.now)
    prompt: str | None = None           # only for traced purposes (LLM_TRACE_PURPOSES)
    response: str | None = None


class JobStepUsage(BaseModel):
    """One step (purpose) of a job on one provider: how many calls, how many failed, tokens, time."""
    purpose: str
    provider: str
    calls: int
    errors: int
    tokens: int                         # successful calls only (what counts)
    avg_ms: int
    cost_usd: float = 0.0
    last_error: str | None = None


class LlmTrace(BaseModel):
    """One traced LLM call: exactly what the model was sent and what it answered."""
    id: int
    created_at: datetime
    purpose: str
    provider: str
    model: str
    tokens: int
    latency_ms: int
    prompt: str
    response: str | None = None


class JobDetails(BaseModel):
    """What happened inside a job: every step's LLM use, plus the traced prompts and answers."""
    job_id: int
    steps: list[JobStepUsage]
    traces: list[LlmTrace]
