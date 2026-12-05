"""
Background jobs (step 7.1): long runs leave the request and go to a worker.

    submit   save a 'queued' row FIRST, then put its id on the queue (a queued id always has a row)
    run      (in the worker) queued -> running -> done | failed; every progress message is saved as it
             happens, and every LLM call is tagged with the job id (cost per job)
    retry    a failed job is never retried automatically (research creates a topic: a blind retry would
             make a duplicate and spend tokens unseen); the user starts a NEW job that points at the old one

Limits per user (step 7.4):
    budget   a daily LLM token budget (UTC), checked at submit: a job that would START over budget is refused
             (429). A running job is never cut off halfway, so one job can go past the budget once.
    one      one active research per user: checked here for a friendly message, and GUARANTEED by a partial
             unique index in the database (two requests in the same instant can't both get through)
    tagged   every LLM call of a job carries its user (user_scope) -> llm_calls.user_id -> the budget
    global   a daily token cap for ALL users together (GLOBAL_DAILY_TOKEN_BUDGET): the LLM keys are shared,
             so open sign-up can't multiply the per-user budget without end
    uploads  at most MAX_ACTIVE_UPLOADS_PER_USER upload jobs queued/running per user (409 above it)

Failures: the job keeps a message for its USER (user_message): our own errors as written, LLM trouble as
"busy", anything else as "Something went wrong (ref job N)"; the full exception goes to the log.

The queue itself (arq on Redis) is injected as `enqueue`, so tests need no Redis.
Two queues (queue_for): 'upload' jobs (extract + OCR: slow, CPU-heavy) go to "uploads", everything else
(research, analyze, index = prepare for questions, draft) to "main". Each queue has its own worker and its
own concurrency, so one user's long OCR never holds up another user's research run.

Following a job live (SSE step 6): the worker publishes "job changed" after each change (job_events.py);
follow() re-reads the job on each signal and hands every new state to the browser's open stream.
follow_uploads() does the same for ALL of a topic's PDFs being read, over one stream (the user's channel).
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.common.logging import get_logger
from app.common.progress import Progress, progress_scope
from app.common.tracing import mark_error, span, to_rows, trace_job
from app.domain.errors import (AllProvidersBusy, AllProvidersFailed, AppError, ConflictError, ExtractionError, ForbiddenError,
                               InvalidInputError, NotFoundError, ProviderRateLimited, ProviderUnavailable,
                               QuotaExceededError, StructuredOutputError, TooManyAttemptsError)
from app.domain.schemas import (JobDetails, JobInfo, JobStepUsage, JobTimeline, LlmTrace, ProviderUsage, TimelineSpan,
                                UsageInfo)
from app.integrations.job_events import JobEvents, NoJobEvents
from app.integrations.llm.run_context import run_scope, user_scope
from app.repositories.job_repository import JobRepository
from app.repositories.llm_call_repository import LlmCallRepository
from app.repositories.models import Job, LlmCall
from app.repositories.session import UnitOfWork
from app.services.timeline import summarize

log = get_logger(__name__)
Enqueue = Callable[..., Awaitable[None]]            # put a job id on a queue: (job_id, queue=..., defer_s=...)
MAX_PREPARE_TRIES = 6        # preparing for questions continues by itself at most this many times
PREPARE_MARGIN_S = 60        # stop preparing this long before the job's time limit (save + queue the rest)
KINDS = ("research", "analyze", "index", "upload", "draft", "ideas")
ACTIVE = ("queued", "running")
UPLOAD_QUEUE_KINDS = ("upload",)         # these run on the "uploads" queue; all other kinds on "main"


def queue_for(kind: str) -> str:
    """Which worker queue a job kind runs on: "uploads" (extract + OCR) or "main"."""
    return "uploads" if kind in UPLOAD_QUEUE_KINDS else "main"


class JobService:
    def __init__(self, unit_of_work: UnitOfWork, enqueue: Enqueue, daily_token_budget: int = 0,
                 events: JobEvents | NoJobEvents | None = None, follow_check_s: float = 15.0,
                 follow_max_s: float = 60.0, job_timeout_s: float = 15 * 60, global_daily_token_budget: int = 0,
                 max_active_uploads: int = 2):
        self.unit_of_work = unit_of_work
        self.global_daily_token_budget = global_daily_token_budget   # all users together; 0 = no limit
        self.max_active_uploads = max_active_uploads        # upload jobs queued/running per user; 0 = no limit
        self.job_timeout_s = job_timeout_s                  # the worker's limit per job (preparing stops before it)
        self.enqueue = enqueue
        self.daily_token_budget = daily_token_budget        # 0 = no limit
        self.events = events or NoJobEvents()               # "job changed" signals (SSE step 6)
        self.follow_check_s = follow_check_s                # re-read this often even without a signal
        self.follow_max_s = follow_max_s                    # then end the stream: the browser reconnects

    # ---------- what users do ----------

    async def submit(self, kind: str, params: dict, user_id: int, retry_of: int | None = None,
                     defer_s: float = 0) -> JobInfo:
        if kind not in KINDS:
            raise ValueError(f"unknown job kind {kind!r} (known: {', '.join(KINDS)})")
        await self.check_budget(user_id)
        busy = ConflictError("you already have a research running: wait for it to finish")
        try:
            async with self.unit_of_work() as session:      # committed BEFORE it is queued
                if kind == "research" and await JobRepository(session).active(user_id, "research"):
                    raise busy                               # the friendly check (a double click)
                if kind == "upload":
                    await self._check_uploads(session, user_id)
                job = await JobRepository(session).create(user_id=user_id, kind=kind, params=params,
                                                          retry_of=retry_of)
                job_id = job.id
        except IntegrityError as e:                          # the database's guarantee (two requests at once)
            if "uq_jobs_one_active_research" in str(e):
                raise busy from None
            raise
        try:
            queue = queue_for(kind)
            await (self.enqueue(job_id, queue=queue, defer_s=defer_s) if defer_s > 0
                   else self.enqueue(job_id, queue=queue))
        except Exception as e:                               # Redis down: say so instead of 'queued' forever
            log.error("job %s: could not queue it: %s: %s", job_id, type(e).__name__, e)
            async with self.unit_of_work() as session:
                await JobRepository(session).fail(job_id, "could not queue the job (the job queue is down): "
                                                          "try again later")
            raise
        await self.events.publish(job_id, user_id)          # a new job: an open Uploads stream picks it up
        return await self.get(job_id, user_id)

    async def get(self, job_id: int, user_id: int) -> JobInfo:
        """One of the user's jobs. Another user's job looks exactly like a missing one."""
        async with self.unit_of_work() as session:
            job = await JobRepository(session).get(job_id)
            if job is None or job.user_id != user_id:
                raise NotFoundError(f"job {job_id} does not exist")
            tokens, cost = await LlmCallRepository(session).usage(job.id)
            return to_info(job, tokens, cost)

    async def details(self, job_id: int, user_id: int) -> JobDetails:
        """What happened inside one of the user's jobs: LLM use per step + the traced prompts/answers."""
        await self.get(job_id, user_id)                      # ownership: another user's job is 'missing'
        async with self.unit_of_work() as session:
            calls = LlmCallRepository(session)
            steps = [JobStepUsage(**s) for s in await calls.steps(job_id)]
            traces = [LlmTrace(id=c.id, created_at=c.created_at, purpose=c.purpose, provider=c.provider,
                               model=c.model, tokens=c.input_tokens + c.output_tokens + c.thinking_tokens,
                               latency_ms=c.latency_ms, prompt=c.prompt, response=c.response)
                      for c in await calls.traces(job_id)]
        return JobDetails(job_id=job_id, steps=steps, traces=traces)

    async def follow(self, job_id: int, user_id: int) -> AsyncIterator[JobInfo | None]:
        """SSE step 6: the job now, then again each time it changes, until it is done or failed.
        Checks the job is yours FIRST (404 before any stream starts), then returns the updates.
        None = nothing changed for a while (the caller sends a keep-alive)."""
        await self.get(job_id, user_id)
        return self._updates(job_id, user_id)

    async def _updates(self, job_id: int, user_id: int) -> AsyncIterator[JobInfo | None]:
        deadline = time.monotonic() + self.follow_max_s
        async with self.events.listen(job_id) as changed:
            info = await self.get(job_id, user_id)           # read AFTER subscribing: no change falls in between
            yield info
            while info.status in ACTIVE and time.monotonic() < deadline:
                signalled = await changed(max(0.1, min(self.follow_check_s, deadline - time.monotonic())))
                latest = await self.get(job_id, user_id)     # the table is the truth; the signal only says "look"
                if latest != info:
                    info = latest
                    yield info
                elif not signalled:
                    yield None

    def follow_uploads(self, user_id: int, topic_id: int) -> AsyncIterator[JobInfo | None]:
        """ONE stream for all of a topic's PDFs being read (the Uploads tab), instead of one per file: each
        active upload job now, then again each time it changes, until none is queued or running. Jobs that
        start while it runs join in. Only `user_id`'s jobs are ever read; the CALLER checks the topic is theirs
        first (404 before the stream starts). None = nothing changed for a while (a keep-alive)."""
        return self._upload_updates(user_id, topic_id)

    async def _upload_updates(self, user_id: int, topic_id: int) -> AsyncIterator[JobInfo | None]:
        deadline = time.monotonic() + self.follow_max_s
        sent: dict[int, JobInfo] = {}
        async with self.events.listen_user(user_id) as changed:   # every job of this user signals here
            signalled = True
            while True:
                async with self.unit_of_work() as session:      # read AFTER subscribing: nothing falls in between
                    rows = [j for j in await JobRepository(session).uploads(user_id, topic_id)
                            if j.status in ACTIVE or j.id in sent]
                news = [info for info in map(to_info, rows) if sent.get(info.id) != info]
                for info in news:
                    sent[info.id] = info
                    yield info
                if not news and not signalled:
                    yield None
                if not any(i.status in ACTIVE for i in sent.values()) or time.monotonic() >= deadline:
                    return
                signalled = await changed(max(0.1, min(self.follow_check_s, deadline - time.monotonic())))

    async def list(self, user_id: int, limit: int = 20) -> list[JobInfo]:
        async with self.unit_of_work() as session:
            return [to_info(j) for j in await JobRepository(session).list_for_user(user_id, limit)]

    async def check_budget(self, user_id: int) -> None:
        """Raise QuotaExceededError (429) if the user's daily LLM budget is used up (jobs and questions), or
        the app's budget for ALL users together (the LLM keys are shared: many sign-ups can't drain them)."""
        usage = await self.usage(user_id, with_providers=False)     # runs before every job and question: keep it light
        wait = int((usage.resets_at - datetime.now(timezone.utc)).total_seconds()) + 1
        if usage.remaining is not None and usage.remaining <= 0:
            raise QuotaExceededError(f"your daily LLM budget ({usage.daily_budget:,} tokens) is used up: it "
                                     f"resets at {usage.resets_at:%H:%M} UTC", retry_after=wait)
        if self.global_daily_token_budget and await self._tokens_today_all_users() >= self.global_daily_token_budget:
            log.warning("the global daily LLM budget (%s tokens) is used up", self.global_daily_token_budget)
            raise QuotaExceededError(f"the app's shared daily LLM budget is used up for today: it resets at "
                                     f"{usage.resets_at:%H:%M} UTC", retry_after=wait)

    async def _tokens_today_all_users(self) -> int:
        """Tokens of every successful chat-model call today (UTC), whoever made it (CLI and evals too: the
        keys are the same). Embeddings left out, as in the per-user budget."""
        midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self.unit_of_work() as session:
            return int(await session.scalar(
                select(func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens
                                              + LlmCall.thinking_tokens), 0))
                .where(LlmCall.status == "ok", LlmCall.created_at >= midnight, LlmCall.purpose != "embed")) or 0)

    async def check_can_upload(self, user_id: int) -> None:
        """409 if the user already has max_active_uploads PDFs queued or being read. Called by the upload
        endpoint BEFORE the file is stored, and again in submit."""
        async with self.unit_of_work() as session:
            await self._check_uploads(session, user_id)

    async def _check_uploads(self, session, user_id: int) -> None:
        # Not a database guarantee (unlike one-research-per-user): two uploads in the same instant can both
        # pass. That only lets a user briefly have one extra; the worker still runs at most worker_max_jobs.
        limit = self.max_active_uploads
        if limit and len(await JobRepository(session).active(user_id, "upload")) >= limit:
            raise ConflictError(f"you already have {limit} PDFs being read: wait for one to finish, "
                                f"then upload the next")

    async def usage(self, user_id: int, with_providers: bool = True) -> UsageInfo:
        """The user's LLM use today (UTC) against the daily budget, and (with_providers) which provider did the
        work and which one is failing: free-tier trouble shows up here before it breaks a job."""
        now = datetime.now(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        async with self.unit_of_work() as session:
            calls = LlmCallRepository(session)
            tokens, cost = await calls.user_usage_since(user_id, midnight)
            providers = await calls.user_providers_since(user_id, midnight) if with_providers else []
        budget = self.daily_token_budget
        return UsageInfo(tokens_today=tokens, cost_today_usd=cost, daily_budget=budget,
                         remaining=max(0, budget - tokens) if budget else None,
                         resets_at=midnight + timedelta(days=1),
                         providers=[ProviderUsage(**p) for p in providers])

    async def retry(self, job_id: int, user_id: int) -> JobInfo:
        """A NEW job with the same request, pointing at the failed one (option A of step 7.1)."""
        old = await self.get(job_id, user_id)
        if old.status != "failed":
            raise ConflictError(f"job {job_id} is {old.status}: only a failed job can be retried")
        return await self.submit(old.kind, old.params, user_id, retry_of=old.id)

    # ---------- what the worker does ----------

    async def run(self, job_id: int, research, uploads=None, drafts=None, ideas=None) -> None:
        """Run one queued job to the end. Never raises for a failed run: the failure is saved on the job.
        `uploads` (an UploadProcessor) runs 'upload' jobs; `drafts` (a DraftService) runs 'draft' jobs;
        `ideas` (an IdeaService) runs 'ideas' jobs."""
        async with self.unit_of_work() as session:
            job = await JobRepository(session).mark_running(job_id)
            if job is None:
                log.warning("job %s: no such row, skipped", job_id)
                return
            kind, params, user_id = job.kind, dict(job.params), job.user_id
        await self.events.publish(job_id, user_id)                   # queued -> running
        say = self._progress(job_id, user_id)
        started = time.monotonic()
        timeline = None
        try:
            # the job's timeline: every span opened while it runs (stages, LLM calls, waits) nests under this one
            with trace_job(f"job {kind}", job_id=job_id, user_id=user_id) as timeline:
                try:
                    topic_id = await self._run_kind(job_id, kind, params, user_id, research, uploads, drafts, ideas,
                                                    say, started)
                    async with self.unit_of_work() as session:
                        await JobRepository(session).finish(job_id, topic_id)
                    await self.events.publish(job_id, user_id)               # done
                except asyncio.CancelledError:               # the worker's time limit, or it is shutting down
                    mark_error("stopped")
                    await self._fail(job_id, "stopped: the job took too long or the worker was shut down", user_id)
                    raise
                except Exception as e:                       # noqa: BLE001 (any failure ends up on the job)
                    mark_error(type(e).__name__)
                    log.exception("job %s (%s) failed: %s: %s", job_id, kind, type(e).__name__, e)   # logs only
                    await self._fail(job_id, user_message(e, job_id), user_id)
        finally:
            if timeline is not None:
                await self._save_timeline(job_id, timeline.spans)

    async def _run_kind(self, job_id: int, kind: str, params: dict, user_id: int, research, uploads, drafts,
                        ideas, say: Progress, started: float) -> int:
        """The work of one job, by kind. Returns the topic the job belongs to."""
        # every LLM call: its job (cost) and user (budget); a long wait anywhere inside: a progress line (announce)
        with run_scope(job_id), user_scope(user_id), progress_scope(say):
            match kind:                                      # every kind by name: an unknown one FAILS the job
                case "research":
                    topic_id = (await research.research(params["topic"], user_id, progress=say, index=False,
                                                        papers=params.get("papers"))).topic_id
                case "analyze":
                    topic_id = (await research.analyze_topic(params["topic_id"], user_id, index=False,
                                                             refresh=bool(params.get("refresh")),
                                                             progress=say)).topic_id
                case "index":
                    if getattr(research, "indexer", None) is None:
                        raise JobError("questions are switched off on this server")
                    topic_id = params["topic_id"]
                case "upload":                               # read + index ONE uploaded PDF (indexes it itself)
                    if uploads is None:
                        raise JobError("this worker can't read uploads (no UploadProcessor)")
                    topic_id = params["topic_id"]
                    await uploads.process(user_id, topic_id, params["document_id"], params.get("filename"), say)
                case "draft":                                # one stage of the draft writer (it marks the draft)
                    if drafts is None:
                        raise JobError("this worker can't write drafts (no DraftService)")
                    topic_id = params["topic_id"]
                    # a revise (one section of a done draft) also says which section and how to change it
                    extra = ({k: params.get(k) for k in ("section", "instruction", "custom")}
                             if params["stage"] == "revise" else {})
                    await drafts.run_stage(params["draft_id"], params["stage"], say, **extra)
                case "ideas":                                # research ideas for an analysed topic (1 LLM call)
                    if ideas is None:
                        raise JobError("this worker can't suggest research ideas (no IdeaService)")
                    topic_id = params["topic_id"]
                    await ideas.generate(topic_id, user_id, say, refresh=bool(params.get("refresh")))
                case _:                                      # never guess (it used to fall through to analyze)
                    raise ValueError(f"unknown job kind {kind!r} (known: {', '.join(KINDS)})")
            if kind not in ("upload", "draft", "ideas") and getattr(research, "indexer", None) is not None:   # now prepare
                left = self.job_timeout_s - (time.monotonic() - started) - PREPARE_MARGIN_S
                await self._prepare(research, topic_id, user_id, say, int(params.get("attempt", 0)), left)
        return topic_id

    async def _save_timeline(self, job_id: int, spans: list) -> None:
        """Save the job's spans (job_spans). A failure here must never touch the job's own result."""
        if not spans:
            return
        try:
            async with self.unit_of_work() as session:
                await JobRepository(session).save_spans(job_id, to_rows(spans))
        except Exception:                                    # noqa: BLE001
            log.exception("job %s: could not save its timeline", job_id)

    async def timeline(self, job_id: int, user_id: int) -> JobTimeline:
        """Where one of the user's jobs spent its time: every span, plus a summary (app/services/timeline.py)."""
        info = await self.get(job_id, user_id)               # ownership: another user's job is 'missing'
        async with self.unit_of_work() as session:
            rows = await JobRepository(session).spans(job_id)
            spans = [TimelineSpan(span_id=r.span_id, parent_id=r.parent_id, name=r.name, kind=r.kind,
                                  start_ms=r.start_ms, duration_ms=r.duration_ms, status=r.status,
                                  attrs=r.attrs or {}) for r in rows]
        return JobTimeline(job_id=job_id, kind=info.kind, status=info.status, summary=summarize(spans), spans=spans)

    async def _prepare(self, research, topic_id: int, user_id: int, say: Progress, attempt: int,
                       time_left_s: float) -> None:
        """Prepare the papers for questions INSIDE the run, after its results are saved (measured 24 Nov
        2026: embedding ~900 passages takes ~10 min on the free tier; when that ran out the job's time, the
        unsaved report was lost). If it can't finish (Gemini's limit, or the run's time is up), the run still
        ends 'done' and preparing continues BY ITSELF in a follow-up job, after the wait Google asked for.
        Only after MAX_PREPARE_TRIES does it give up (an index job then fails; the Ask tab offers a retry)."""
        with span("prepare for questions", topic_id=topic_id, attempt=attempt):
            outcome = await research.prepare(topic_id, user_id, progress=say, time_budget_s=max(30.0, time_left_s))
        if outcome.done:
            await say("ready for questions")
            return
        if attempt + 1 >= MAX_PREPARE_TRIES:
            message = f"not ready for questions after {MAX_PREPARE_TRIES} tries: {outcome.reason}"
            if attempt > 0:                                  # a follow-up index job: this is its failure
                log.warning("topic %s: %s", topic_id, message)
                raise JobError(f"not ready for questions after {MAX_PREPARE_TRIES} tries: try again later")
            await say(message)
            return
        wait = (outcome.retry_after + 5) if outcome.retry_after else 0
        at = datetime.now(timezone.utc) + timedelta(seconds=wait)
        try:
            job = await self.submit("index", {"topic_id": topic_id, "attempt": attempt + 1,
                                              "not_before": at.isoformat()}, user_id, defer_s=wait)
        except Exception as e:                               # noqa: BLE001 (never fail a saved research)
            log.warning("could not queue the follow-up index job for topic %s: %s", topic_id, e)
            await say(f"not ready for questions yet ({outcome.reason}); open the Ask tab to try again")
            return
        why = ("Gemini's embedding limit is reached" if outcome.retry_after else outcome.reason)
        when = f"at {at:%H:%M} UTC" if wait else "now"
        await say(f"{why}: preparing for questions continues by itself {when} (job #{job.id})")

    def _progress(self, job_id: int, user_id: int | None = None) -> Progress:
        async def say(message: str) -> None:                 # own short transaction: visible at once
            async with self.unit_of_work() as session:
                await JobRepository(session).add_progress(job_id, message)
            await self.events.publish(job_id, user_id)               # after the commit: a follower reads the new row
        return say

    async def _fail(self, job_id: int, error: str, user_id: int | None = None) -> None:
        async with self.unit_of_work() as session:
            await JobRepository(session).fail(job_id, error)
        await self.events.publish(job_id, user_id)


class JobError(AppError):
    """A job failure whose message is written FOR the user (shown as it is on the job)."""


# Errors whose message is our own, written for the user: shown as they are. (ExtractionError: why THEIR PDF
# could not be read, e.g. "PDF is password-protected".) Everything else may hold provider replies, URLs, SQL
# or paths: the user gets a reference, the details go to the log (log.exception in run).
USER_FACING = (JobError, NotFoundError, ConflictError, InvalidInputError, ForbiddenError, TooManyAttemptsError,
               ExtractionError)
LLM_BUSY = "the AI models are busy or out of free quota right now: try again in a while"


def user_message(error: Exception, job_id: int) -> str:
    """What a failed job tells its user (JobInfo.error, the jobs stream). Never raw exception text."""
    if isinstance(error, USER_FACING):
        return str(error)
    if isinstance(error, AllProvidersBusy):          # circuit breaker: which provider is free again when
        return error.user_message
    if isinstance(error, (ProviderRateLimited, ProviderUnavailable, AllProvidersFailed)):
        return LLM_BUSY
    if isinstance(error, StructuredOutputError):
        return "the AI model kept giving answers that could not be used: try again"
    return f"Something went wrong (ref job {job_id})"


def to_info(job: Job, tokens: int = 0, cost: float = 0.0) -> JobInfo:
    return JobInfo(id=job.id, kind=job.kind, params=job.params, status=job.status, progress=job.progress,
                   topic_id=job.topic_id, error=job.error, retry_of=job.retry_of, created_at=job.created_at,
                   started_at=job.started_at, finished_at=job.finished_at, tokens=tokens, cost_usd=cost)
