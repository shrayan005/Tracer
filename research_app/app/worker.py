"""
The background workers (step 7.1): run jobs from two Redis queues (arq), each with its own concurrency.

    main      research, analyze, index ("prepare for questions"), draft, ideas   WORKER_MAX_JOBS (2) at a time
              (draft = outline, write or revise one section)
    uploads   upload: read an uploaded PDF, OCR it if scanned (slow)       UPLOAD_WORKER_MAX_JOBS (2) at a time

So one user's long OCR never holds up another user's research run. JobService.queue_for() picks the queue.
Run BOTH (in WSL, from research_app/), next to the web server (start.sh does this):
    arq app.worker.WorkerSettings              # the main queue
    arq app.worker.UploadWorkerSettings        # the uploads queue (without it, uploads stay 'queued')

Each job's state lives in the jobs table (see job_service.py); Redis only carries "please run job 42".
"""

import asyncio
from datetime import timedelta

from arq import cron
from arq.connections import RedisSettings

from app.common.logging import get_logger, setup_logging
from app.common.tracing import setup_tracing
from app.config import get_settings
from app.dependencies import (close_resources, get_draft_service, get_idea_service, get_job_service,
                              get_oauth_provider,
                              get_research_service, get_support_checker, get_upload_processor)
from app.repositories.job_repository import JobRepository
from app.repositories.session import session_scope

log = get_logger(__name__)
settings = get_settings()


async def run_job(ctx: dict, job_id: int) -> None:
    await get_job_service().run(job_id, get_research_service(), uploads=get_upload_processor(),
                                drafts=get_draft_service(), ideas=get_idea_service())


async def startup(ctx: dict) -> None:
    setup_logging(settings.log_level)
    setup_tracing(settings.tracing_enabled)          # job timelines (job_spans)
    await housekeeping(ctx)
    queue = ctx.get("queue_label", "main")
    limit = settings.upload_worker_max_jobs if queue == "uploads" else settings.worker_max_jobs
    if queue == "main":                              # drafts run here: load their support model in the background
        ctx["support_warm_up"] = asyncio.create_task(warm_support_model())
    log.info("worker ready (%s queue): up to %d jobs at a time", queue, limit)


async def warm_support_model() -> None:
    """Load the drafts' local support-check model (support_check.py) at start, in a worker thread. Measured
    3 Dec 2026 (live draft smoke run): its first load took ~5 s INSIDE the first draft, holding a writer slot, so
    the next section waited. Never fatal: without the model, drafts are written without the support check."""
    checker = get_support_checker()
    if checker is None:                              # SUPPORT_CHECK=off
        return
    try:
        await checker.score([("Caffeine improved time-trial performance.", "Caffeine improved performance.")])
    except Exception as e:                           # noqa: BLE001 (SupportCheckUnavailable, or anything else)
        log.warning("support model not loaded at start (drafts will try again later): %s", e)


async def housekeeping(ctx: dict) -> None:
    """Tidy up at start and once a day (3 Dec 2026). Never stops the worker from starting."""
    try:
        async with session_scope() as session:
            jobs = JobRepository(session)
            # 'running' well past the time limit: a worker that was stopped mid-run
            stuck = await jobs.fail_stuck(timedelta(minutes=settings.job_timeout_minutes + 1))
            # 'queued' for a day: its Redis entry is gone, it will never start
            lost = await jobs.fail_never_started(timedelta(days=1))
        if stuck or lost:
            log.warning("marked %d stuck and %d never-started job(s) as failed", stuck, lost)
        if settings.mcp_http_enabled:
            expired = await get_oauth_provider().delete_expired_tokens()
            if expired:
                log.info("deleted %d expired OAuth token(s)", expired)
    except Exception:                                    # noqa: BLE001 (housekeeping must never block jobs)
        log.exception("housekeeping failed")


async def startup_uploads(ctx: dict) -> None:
    ctx["queue_label"] = "uploads"
    await startup(ctx)


async def shutdown(ctx: dict) -> None:
    await close_resources()


class WorkerSettings:
    """The main queue (arq's default name, so jobs queued before the split still run here)."""
    functions = [run_job]
    cron_jobs = [cron(housekeeping, hour={3}, minute={30})]   # daily at 03:30 UTC (and at start, see startup)
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = settings.worker_max_jobs          # free-tier LLM limits: a few topics at a time is plenty
    job_timeout = settings.job_timeout_minutes * 60
    max_tries = 1                                # never retried automatically (see job_service.py)
    keep_result = 3600                           # arq's own result record; OUR state is in the jobs table


class UploadWorkerSettings:
    """The uploads queue: extract + OCR of uploaded PDFs, with its own concurrency. (Every setting is written
    out: arq reads only a settings class's OWN attributes, not inherited ones.)"""
    functions = [run_job]
    on_startup = startup_uploads
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.upload_queue_name
    max_jobs = settings.upload_worker_max_jobs
    job_timeout = settings.job_timeout_minutes * 60
    max_tries = 1
    keep_result = 3600
