"""Background jobs (step 7.1): submit, run, fail, retry, ownership. In-memory fakes: no Redis, no database."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from sqlalchemy.exc import IntegrityError

from app.domain.errors import (AllProvidersFailed, ConflictError, ExtractionError, NotFoundError,
                               ProviderRateLimited, ProviderUnavailable, QuotaExceededError, StructuredOutputError)
from app.integrations.llm.run_context import current_run_id, current_user_id
from app.services import job_service as js
from app.services.job_service import JobService

ROWS: dict[int, SimpleNamespace] = {}
EVENTS: list[str] = []
QUEUES: dict[int, str] = {}


class FakeJobRepository:
    def __init__(self, session):
        pass

    async def create(self, *, user_id, kind, params, retry_of=None):
        job = SimpleNamespace(id=len(ROWS) + 1, user_id=user_id, kind=kind, params=params, status="queued",
                              progress=[], topic_id=None, error=None, retry_of=retry_of,
                              created_at=datetime.now(timezone.utc), started_at=None, finished_at=None)
        ROWS[job.id] = job
        EVENTS.append(f"row {job.id}")
        return job

    async def get(self, job_id):
        return ROWS.get(job_id)

    async def list_for_user(self, user_id, limit=20):
        return [j for j in reversed(ROWS.values()) if j.user_id == user_id][:limit]

    async def active(self, user_id, kind):
        return [j for j in ROWS.values() if j.user_id == user_id and j.kind == kind
                and j.status in ("queued", "running")]

    async def mark_running(self, job_id):
        job = ROWS.get(job_id)
        if job:
            job.status, job.started_at = "running", datetime.now(timezone.utc)
        return job

    async def add_progress(self, job_id, message):
        ROWS[job_id].progress = [*ROWS[job_id].progress, {"at": "2026-11-23T10:00:00", "message": message}]

    async def finish(self, job_id, topic_id):
        ROWS[job_id].status, ROWS[job_id].topic_id = "done", topic_id

    async def fail(self, job_id, error, topic_id=None):
        ROWS[job_id].status, ROWS[job_id].error = "failed", error

    async def uploads(self, user_id, topic_id):
        return [j for j in reversed(ROWS.values()) if j.user_id == user_id and j.kind == "upload"
                and j.params.get("topic_id") == topic_id]


class FakeUsage:
    TODAY = 0                                    # tokens the user already used today
    PROVIDER_QUERIES = 0

    def __init__(self, session):
        pass

    async def usage(self, run_id):
        return 1234, 0.0

    async def steps(self, run_id):
        return [{"purpose": "plan", "provider": "groq", "calls": 2, "errors": 1, "tokens": 800, "avg_ms": 700,
                 "cost_usd": 0.0, "last_error": "429"}]

    async def traces(self, run_id):
        return [SimpleNamespace(id=5, created_at=datetime.now(timezone.utc), purpose="plan", provider="groq",
                                model="m", input_tokens=700, output_tokens=100, thinking_tokens=0,
                                latency_ms=700, prompt="### user: topic", response="{}")]

    async def user_usage_since(self, user_id, since):
        assert since.hour == 0 and since.minute == 0           # counted from midnight UTC
        return FakeUsage.TODAY, 0.01

    async def user_providers_since(self, user_id, since):
        FakeUsage.PROVIDER_QUERIES += 1
        return [{"provider": "gemini", "ok_calls": 12, "failed_calls": 0, "tokens": FakeUsage.TODAY,
                 "last_error": None, "last_error_at": None},
                {"provider": "groq", "ok_calls": 0, "failed_calls": 3, "tokens": 0,
                 "last_error": "429 rate limited", "last_error_at": since}]


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    ROWS.clear()
    EVENTS.clear()
    QUEUES.clear()
    FakeUsage.TODAY = 0
    FakeUsage.PROVIDER_QUERIES = 0
    monkeypatch.setattr(js, "JobRepository", FakeJobRepository)
    monkeypatch.setattr(js, "LlmCallRepository", FakeUsage)


def service(fail_enqueue=False, budget=0) -> JobService:
    async def enqueue(job_id, defer_s=0, queue="main"):
        if fail_enqueue:
            raise ConnectionError("redis is down")
        QUEUES[job_id] = queue
        EVENTS.append(f"queued {job_id}" + (f" in {defer_s:.0f}s" if defer_s else ""))
    return JobService(fake_unit_of_work, enqueue, daily_token_budget=budget)


class FakeResearch:
    def __init__(self, error=None, cancel=False):
        self.error, self.cancel, self.seen_run_id = error, cancel, None

    async def research(self, topic, user_id, progress=None, *, index=True, papers=None):
        self.seen_papers = papers
        self.seen_index = index
        self.seen_run_id, self.seen_user_id = current_run_id(), current_user_id()
        await progress("planning and searching...")
        await progress("summarising 10 selected papers...")
        if self.cancel:
            raise asyncio.CancelledError()
        if self.error:
            raise self.error
        return SimpleNamespace(topic_id=259)

    async def analyze_topic(self, topic_id, user_id, *, refresh=False, progress=None, index=True):
        self.seen_index = index
        await progress(f"analysing topic {topic_id} (refresh={refresh})")
        return SimpleNamespace(topic_id=topic_id)


# ---------- submit ----------

async def test_the_row_is_saved_before_the_job_is_queued():
    job = await service().submit("research", {"topic": "creatine"}, user_id=1)
    assert EVENTS == ["row 1", "queued 1"] and job.status == "queued" and job.tokens == 1234


async def test_uploads_go_to_their_own_queue_and_everything_else_to_main():
    jobs = service()
    upload = await jobs.submit("upload", {"topic_id": 1, "document_id": 2}, user_id=1)
    research = await jobs.submit("research", {"topic": "creatine"}, user_id=2)
    analyze = await jobs.submit("analyze", {"topic_id": 119}, user_id=3)
    index = await jobs.submit("index", {"topic_id": 119}, user_id=3, defer_s=30)     # "prepare for questions"
    draft = await jobs.submit("draft", {"topic_id": 119, "draft_id": 1, "stage": "outline"}, user_id=3)
    assert QUEUES == {upload.id: "uploads", research.id: "main", analyze.id: "main", index.id: "main",
                      draft.id: "main"}
    assert {k: js.queue_for(k) for k in js.KINDS} == {"research": "main", "analyze": "main", "index": "main",
                                                      "upload": "uploads", "draft": "main", "ideas": "main"}


async def test_a_queue_failure_marks_the_job_failed_instead_of_queued_forever():
    with pytest.raises(ConnectionError):
        await service(fail_enqueue=True).submit("research", {"topic": "x"}, user_id=1)
    assert ROWS[1].status == "failed" and "could not queue" in ROWS[1].error


async def test_unknown_kinds_are_refused():
    with pytest.raises(ValueError, match="unknown job kind"):
        await service().submit("delete everything", {}, user_id=1)


# ---------- run (the worker) ----------

async def test_run_saves_progress_in_order_and_the_result():
    s, research = service(), FakeResearch()
    job = await s.submit("research", {"topic": "creatine"}, user_id=1)
    await s.run(job.id, research)
    done = await s.get(job.id, user_id=1)
    assert done.status == "done" and done.topic_id == 259
    assert [p.message for p in done.progress] == ["planning and searching...", "summarising 10 selected papers..."]
    assert research.seen_run_id == job.id                 # LLM calls are tagged with the job id ...
    assert research.seen_user_id == 1                     # ... and its owner (the daily budget, 7.4)


async def test_analyze_jobs_pass_the_topic_and_refresh():
    s = service()
    job = await s.submit("analyze", {"topic_id": 119, "refresh": True}, user_id=1)
    await s.run(job.id, FakeResearch())
    done = await s.get(job.id, user_id=1)
    assert done.topic_id == 119 and done.progress[0].message == "analysing topic 119 (refresh=True)"


async def test_a_crash_is_saved_on_the_job_and_does_not_stop_the_worker():
    s = service()
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    await s.run(job.id, FakeResearch(error=RuntimeError("password=hunter2 at /srv/app.py")))   # no exception escapes
    failed = await s.get(job.id, user_id=1)
    assert failed.status == "failed" and failed.error == f"Something went wrong (ref job {job.id})"   # no raw text
    assert len(failed.progress) == 2                      # what happened before the crash is kept


@pytest.mark.parametrize("error, shown", [
    (ConflictError("this topic has no papers yet"), "this topic has no papers yet"),     # our own words: as is
    (ExtractionError("PDF is password-protected"), "PDF is password-protected"),
    (AllProvidersFailed([ProviderRateLimited("groq", "429 {\"key\": \"gsk_...\"}")]), js.LLM_BUSY),
    (ProviderUnavailable("gemini", "503 upstream"), js.LLM_BUSY),
    (StructuredOutputError("bad json: {...}"), "the AI model kept giving answers that could not be used: try again"),
    (KeyError("topic_id"), "Something went wrong (ref job 1)"),
])
async def test_a_failed_job_shows_only_a_message_meant_for_its_user(error, shown):
    s = service()
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    await s.run(job.id, FakeResearch(error=error))
    assert (await s.get(job.id, user_id=1)).error == shown


async def test_an_unknown_kind_in_a_row_fails_instead_of_running_an_analysis():
    s, research = service(), FakeResearch()
    job = await s.submit("analyze", {"topic_id": 119}, user_id=1)
    ROWS[job.id].kind = "mystery"                         # e.g. a row written by a newer version of the app
    called = []

    async def analyze_topic(*args, **kwargs):
        called.append(args)
    research.analyze_topic = analyze_topic                # it used to fall through to this
    await s.run(job.id, research)
    assert ROWS[job.id].status == "failed" and called == []
    assert ROWS[job.id].error == f"Something went wrong (ref job {job.id})"


async def test_the_time_limit_marks_the_job_failed_and_still_stops_it():
    s = service()
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    with pytest.raises(asyncio.CancelledError):           # the worker must still see the cancellation
        await s.run(job.id, FakeResearch(cancel=True))
    assert ROWS[job.id].status == "failed" and "took too long" in ROWS[job.id].error


# ---------- retry and ownership ----------

async def test_only_a_failed_job_can_be_retried_as_a_new_job():
    s = service()
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    with pytest.raises(ConflictError, match="only a failed job"):
        await s.retry(job.id, user_id=1)
    await s.run(job.id, FakeResearch(error=RuntimeError("boom")))
    again = await s.retry(job.id, user_id=1)
    assert again.id != job.id and again.retry_of == job.id and again.params == {"topic": "x"}
    assert again.status == "queued"


async def test_another_users_job_looks_like_a_missing_one():
    s = service()
    job = await s.submit("research", {"topic": "private"}, user_id=1)
    with pytest.raises(NotFoundError, match=f"job {job.id} does not exist"):
        await s.get(job.id, user_id=2)
    assert await s.list(user_id=2) == [] and len(await s.list(user_id=1)) == 1


async def test_one_research_at_a_time_per_user():
    s = service()
    first = await s.submit("research", {"topic": "creatine"}, user_id=1)
    with pytest.raises(ConflictError, match="already have a research running"):
        await s.submit("research", {"topic": "creatine again"}, user_id=1)      # a double click
    assert (await s.submit("research", {"topic": "mine"}, user_id=2)).status == "queued"   # other users: fine
    assert (await s.submit("analyze", {"topic_id": 119}, user_id=1)).status == "queued"   # analyze: fine
    await s.run(first.id, FakeResearch())
    assert (await s.submit("research", {"topic": "next"}, user_id=1)).status == "queued"  # after it ends: fine


# ---------- per-user limits (step 7.4) ----------

async def test_a_job_over_the_daily_budget_is_refused_with_the_reset_time():
    FakeUsage.TODAY = 250_000
    with pytest.raises(QuotaExceededError, match="daily LLM budget") as error:
        await service(budget=250_000).submit("analyze", {"topic_id": 119}, user_id=1)
    assert 0 < error.value.retry_after <= 24 * 3600 and ROWS == {}          # nothing was created


async def test_the_global_daily_budget_stops_everyone_once_used_up(monkeypatch):
    s = JobService(fake_unit_of_work, lambda job_id, **_: None, daily_token_budget=250_000,
                   global_daily_token_budget=1_000_000)
    used = {"all": 999_999}

    async def all_users():
        return used["all"]
    monkeypatch.setattr(s, "_tokens_today_all_users", all_users)
    await s.check_budget(user_id=1)                       # under both budgets
    used["all"] = 1_000_000                               # many users, each under their own budget
    with pytest.raises(QuotaExceededError, match="shared daily LLM budget") as error:
        await s.check_budget(user_id=1)
    assert 0 < error.value.retry_after <= 24 * 3600


async def test_usage_and_an_unlimited_budget():
    FakeUsage.TODAY = 40_000
    usage = await service(budget=250_000).usage(user_id=1)
    assert (usage.tokens_today, usage.remaining) == (40_000, 210_000) and usage.resets_at.hour == 0
    FakeUsage.TODAY = 10_000_000
    assert (await service(budget=0).usage(user_id=1)).remaining is None       # 0 = no limit
    assert (await service(budget=0).submit("analyze", {"topic_id": 1}, user_id=1)).status == "queued"


async def test_usage_shows_which_provider_works_and_which_fails():
    FakeUsage.TODAY = 40_000
    usage = await service(budget=250_000).usage(user_id=1)
    gemini, groq = usage.providers
    assert (gemini.provider, gemini.tokens, gemini.failed_calls) == ("gemini", 40_000, 0)
    assert (groq.failed_calls, groq.last_error) == (3, "429 rate limited")


async def test_the_budget_check_skips_the_provider_breakdown():
    await service(budget=250_000).submit("analyze", {"topic_id": 1}, user_id=1)   # runs check_budget
    assert FakeUsage.PROVIDER_QUERIES == 0                                      # one query per submit, not two


async def test_the_database_guarantee_becomes_a_friendly_409(monkeypatch):
    async def racing_create(self, **kw):           # another request created the active research first
        raise IntegrityError("INSERT", {}, Exception(
            'duplicate key value violates unique constraint "uq_jobs_one_active_research"'))
    monkeypatch.setattr(FakeJobRepository, "create", racing_create)
    with pytest.raises(ConflictError, match="already have a research running"):
        await service().submit("research", {"topic": "x"}, user_id=1)


# ---------- following a job live (SSE step 6) ----------

class MemoryJobEvents:
    """In-memory stand-in for the Redis signals: publish() wakes whoever listens to that job."""

    def __init__(self):
        self.published: list[int] = []
        self.waiting: dict = {}

    async def publish(self, job_id, user_id=None):
        self.published.append(job_id)
        for key in (job_id, ("user", user_id)):
            if key in self.waiting:
                self.waiting[key].set()

    def listen_user(self, user_id):
        return self.listen(("user", user_id))

    @asynccontextmanager
    async def listen(self, job_id):
        signal = self.waiting.setdefault(job_id, asyncio.Event())

        async def changed(timeout):
            try:
                await asyncio.wait_for(signal.wait(), timeout)
            except asyncio.TimeoutError:
                return False
            signal.clear()
            return True
        yield changed


class SlowResearch(FakeResearch):
    """Like FakeResearch, but takes a moment between steps (as a real run does)."""

    async def research(self, topic, user_id, progress=None, *, index=True, papers=None):
        self.seen_papers = papers
        self.seen_index = index
        for step in ("planning and searching...", "screening 40 papers...", "summarising 10 papers..."):
            await asyncio.sleep(0.02)
            await progress(step)
        return SimpleNamespace(topic_id=259)


async def test_a_follower_sees_each_change_as_the_worker_publishes_it():
    events = MemoryJobEvents()
    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), events=events,
                      follow_check_s=30, follow_max_s=30)          # long timer: only signals can explain updates
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    updates = await jobs.follow(job.id, user_id=1)
    seen = [await anext(updates)]                                  # subscribed and has the first state
    worker = asyncio.create_task(jobs.run(job.id, SlowResearch()))
    seen += [info async for info in updates if info is not None]   # ends by itself when the job is done
    await worker
    assert [i.status for i in seen][0] == "queued" and seen[-1].status == "done" and seen[-1].topic_id == 259
    counts = [len(i.progress) for i in seen]
    assert counts == sorted(counts) and len(set(counts)) >= 3      # the steps arrived one after another ...
    assert counts[-1] == 3                                         # ... and changes close together merge:
    assert events.published == [job.id] * 6               # 6 signals (queued, running, 3 messages, done)


async def test_without_signals_a_follower_still_catches_up_on_its_timer():
    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), follow_check_s=0.02, follow_max_s=5)
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    updates = await jobs.follow(job.id, user_id=1)
    assert (await anext(updates)).status == "queued"
    ROWS[job.id].status = "failed"                                 # changed with nobody publishing
    assert (await anext(updates)).status == "failed"
    assert [i async for i in updates] == []                       # a finished job ends the stream


async def test_a_quiet_job_gets_keep_alives_and_the_stream_ends_after_its_time():
    # (a follower waits at least 0.1 s per round, so it can never spin)
    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), follow_check_s=0.1, follow_max_s=0.35)
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    rest = [i async for i in await jobs.follow(job.id, user_id=1)]
    assert rest[0].status == "queued" and len(rest) > 2 and all(i is None for i in rest[1:])


async def test_following_someone_elses_job_fails_before_any_stream():
    jobs = service()
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    with pytest.raises(NotFoundError):
        await jobs.follow(job.id, user_id=2)


async def test_a_redis_failure_never_fails_the_job():
    from redis.exceptions import ConnectionError as RedisDown

    from app.integrations.job_events import JobEvents

    class DeadRedis:
        async def publish(self, *_):
            raise RedisDown("redis is down")

    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), events=JobEvents(DeadRedis()))
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    await jobs.run(job.id, FakeResearch())
    assert ROWS[job.id].status == "done"


async def test_the_events_endpoint_streams_the_job_until_it_ends():
    import httpx

    from app.dependencies import get_job_service, require_user_id
    from app.main import app

    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), follow_check_s=0.01)
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    ROWS[job.id].status = "done"
    app.dependency_overrides.update({get_job_service: lambda: jobs, require_user_id: lambda: 1})
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.get(f"/api/jobs/{job.id}/events")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            assert r.text.startswith("retry: 1000") and r.text.count("event: job") == 1 and '"status": "done"' in r.text
            assert (await client.get("/api/jobs/999/events")).status_code == 404
    finally:
        app.dependency_overrides.clear()


# ---------- following ALL of a topic's uploads over one stream ----------

async def test_one_upload_stream_follows_every_pdf_of_the_topic_and_only_yours():
    events = MemoryJobEvents()
    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), events=events,
                      follow_check_s=30, follow_max_s=30, max_active_uploads=0)   # only signals explain updates
    first =await jobs.submit("upload", {"topic_id": 7, "document_id": 1}, user_id=1)
    await jobs.submit("upload", {"topic_id": 7, "document_id": 9}, user_id=2)     # someone else's: never sent
    await jobs.submit("upload", {"topic_id": 8, "document_id": 3}, user_id=1)     # another topic: not sent
    updates = jobs.follow_uploads(user_id=1, topic_id=7)
    assert [(i.id, i.status) for i in [await anext(updates)]] == [(first.id, "queued")]

    second = await jobs.submit("upload", {"topic_id": 7, "document_id": 2}, user_id=1)   # joins the stream
    assert (await anext(updates)).id == second.id
    ROWS[first.id].status = "running"
    await jobs._progress(first.id, 1)("reading page 1 of 3")      # what the worker does: save, then signal
    seen = await anext(updates)
    assert seen.id == first.id and seen.status == "running" and seen.progress[-1].message == "reading page 1 of 3"

    ROWS[first.id].status = ROWS[second.id].status = "done"
    await events.publish(second.id, 1)
    finished = [await anext(updates), await anext(updates)]
    assert {(i.id, i.status) for i in finished} == {(first.id, "done"), (second.id, "done")}
    assert [i async for i in updates] == []                       # nothing left to read: the stream ends
    assert {p for p in events.published} == {1, 2, 3, 4}         # every change signalled (user channel too)


async def test_upload_events_endpoint_checks_the_topic_first_and_ends_idle():
    import httpx

    from app.dependencies import get_job_service, get_upload_service, require_user_id
    from app.main import app

    class FakeUploadService:                                      # topic 7 is user 1's
        async def list(self, user_id, topic_id):
            if (user_id, topic_id) != (1, 7):
                raise NotFoundError(f"topic {topic_id} does not exist")
            return []

    jobs = JobService(fake_unit_of_work, lambda _id, **_: asyncio.sleep(0), follow_check_s=0.1, follow_max_s=0.3)
    job = await jobs.submit("upload", {"topic_id": 7, "document_id": 1}, user_id=1)
    ROWS[job.id].status = "done"
    user = {"id": 1}
    app.dependency_overrides.update({get_job_service: lambda: jobs, get_upload_service: FakeUploadService,
                                     require_user_id: lambda: user["id"]})
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.get("/api/topics/7/uploads/events")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            assert r.text.startswith("retry: 1000") and "event: job" not in r.text     # nothing active
            assert r.text.rstrip().endswith('event: idle\ndata: {}')
            ROWS[job.id].status = "running"
            r = await client.get("/api/topics/7/uploads/events")
            assert f'"id": {job.id}' in r.text and '"status": "running"' in r.text
            assert "event: idle" not in r.text                     # still reading: ended by time, browser reconnects
            user["id"] = 2                                         # another user: 404 before any stream
            r = await client.get("/api/topics/7/uploads/events")
            assert r.status_code == 404 and "event:" not in r.text
    finally:
        app.dependency_overrides.clear()


# ---------- preparing for questions happens IN the run, and continues by itself ----------

def preparing(*outcomes):
    """A FakeResearch whose prepare() returns the given outcomes in order."""
    from app.services.research_service import PrepareOutcome
    research = FakeResearch()
    research.indexer = object()                           # questions switched on
    research.prepared = []
    script = [o if isinstance(o, PrepareOutcome) else PrepareOutcome(**o) for o in outcomes]

    async def prepare(topic_id, user_id, progress=None, time_budget_s=None):
        research.prepared.append((topic_id, time_budget_s))
        return script.pop(0)
    research.prepare = prepare
    return research


async def test_a_research_job_saves_then_prepares_in_the_same_run():
    s, research = service(), preparing({"done": True})
    job = await s.submit("research", {"topic": "creatine"}, user_id=1)
    await s.run(job.id, research)
    assert research.seen_index is False                   # not inside research(): after its results are saved
    assert research.prepared[0][0] == 259 and research.prepared[0][1] > 600   # most of the 15 minutes left
    assert ROWS[1].status == "done" and len(ROWS) == 1
    assert ROWS[1].progress[-1]["message"] == "ready for questions"


async def test_a_quota_stop_continues_by_itself_after_the_wait():
    s, research = service(), preparing({"done": False, "reason": "quota", "retry_after": 1284})
    job = await s.submit("research", {"topic": "creatine"}, user_id=1)
    await s.run(job.id, research)
    assert ROWS[1].status == "done"                       # the research itself succeeded
    follow = ROWS[2]
    assert follow.kind == "index" and follow.params["topic_id"] == 259 and follow.params["attempt"] == 1
    assert "queued 2 in 1289s" in EVENTS                  # Google's wait + 5 s
    assert "continues by itself at" in ROWS[1].progress[-1]["message"]


async def test_the_follow_up_job_keeps_going_until_done():
    s, research = service(), preparing({"done": False, "reason": "time"}, {"done": True})
    job = await s.submit("index", {"topic_id": 7, "attempt": 1}, user_id=1)
    await s.run(job.id, research)                         # stops: time is up -> attempt 2, right away
    assert ROWS[1].status == "done" and ROWS[2].params["attempt"] == 2 and "queued 2" in EVENTS
    await s.run(2, research)
    assert ROWS[2].status == "done" and len(ROWS) == 2


async def test_it_gives_up_after_the_last_try():
    s, research = service(), preparing({"done": False, "reason": "quota", "retry_after": 60})
    job = await s.submit("index", {"topic_id": 7, "attempt": js.MAX_PREPARE_TRIES - 1}, user_id=1)
    await s.run(job.id, research)
    assert ROWS[1].status == "failed" and "after 6 tries" in ROWS[1].error and len(ROWS) == 1


async def test_a_failed_follow_up_queue_never_fails_the_research():
    s, research = service(budget=1), preparing({"done": False, "reason": "quota", "retry_after": 60})
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    FakeUsage.TODAY = 5                                   # budget used up by the research itself
    await s.run(job.id, research)
    assert ROWS[1].status == "done" and len(ROWS) == 1
    assert "open the Ask tab" in ROWS[1].progress[-1]["message"]


async def test_details_show_steps_and_traces_only_to_the_owner():
    s = service()
    job = await s.submit("research", {"topic": "x"}, user_id=1)
    details = await s.details(job.id, user_id=1)
    assert details.steps[0].purpose == "plan" and details.steps[0].errors == 1
    assert details.traces[0].tokens == 800 and details.traces[0].prompt == "### user: topic"
    with pytest.raises(NotFoundError):
        await s.details(job.id, user_id=2)


async def test_the_chosen_paper_count_reaches_the_research():
    s, research = service(), FakeResearch()
    job = await s.submit("research", {"topic": "creatine", "papers": 15}, user_id=1)
    await s.run(job.id, research)
    assert research.seen_papers == 15


# ---------- upload jobs (upload step 3) ----------

class FakeUploads:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    async def process(self, user_id, topic_id, document_id, filename, say):
        self.calls.append((user_id, topic_id, document_id, filename, current_user_id()))
        await say("reading the PDF...")
        if self.error:
            raise self.error
        await say("ready for questions")
        return 900


class PreparingResearch(FakeResearch):
    indexer = object()                                  # questions switched on: research jobs prepare a topic

    async def prepare(self, *args, **kwargs):
        raise AssertionError("an upload indexes its own paper: the topic must not be re-prepared")


async def test_upload_job_runs_the_processor_and_skips_topic_preparing():
    s, uploads = service(), FakeUploads()
    job = await s.submit("upload", {"topic_id": 119, "document_id": 4, "filename": "a.pdf"}, user_id=1)
    await s.run(job.id, PreparingResearch(), uploads=uploads)
    done = await s.get(job.id, user_id=1)
    assert done.status == "done" and done.topic_id == 119
    assert [p.message for p in done.progress] == ["reading the PDF...", "ready for questions"]
    assert uploads.calls == [(1, 119, 4, "a.pdf", 1)]  # LLM calls inside are charged to the uploader


async def test_upload_job_failure_is_saved_on_the_job():
    s = service()
    job = await s.submit("upload", {"topic_id": 119, "document_id": 4}, user_id=1)
    await s.run(job.id, FakeResearch(), uploads=FakeUploads(ExtractionError("could not read this PDF: scanned")))
    failed = await s.get(job.id, user_id=1)
    assert failed.status == "failed" and failed.error == "could not read this PDF: scanned"


async def test_at_most_two_uploads_are_read_at_once_per_user():
    s = service()
    for document_id in (1, 2):
        await s.submit("upload", {"topic_id": 119, "document_id": document_id}, user_id=1)
    with pytest.raises(ConflictError, match="already have 2 PDFs being read"):
        await s.check_can_upload(user_id=1)              # the endpoint asks BEFORE storing the file
    with pytest.raises(ConflictError, match="already have 2 PDFs being read"):
        await s.submit("upload", {"topic_id": 119, "document_id": 3}, user_id=1)
    await s.check_can_upload(user_id=2)                  # other users: fine
    ROWS[1].status = "done"
    assert (await s.submit("upload", {"topic_id": 119, "document_id": 3}, user_id=1)).status == "queued"


async def test_upload_job_without_a_processor_fails_clearly():
    s = service()
    job = await s.submit("upload", {"topic_id": 119, "document_id": 4}, user_id=1)
    await s.run(job.id, FakeResearch())
    assert "can't read uploads" in (await s.get(job.id, user_id=1)).error
