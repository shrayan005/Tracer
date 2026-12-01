"""Job timelines (tracing with OpenTelemetry): spans, nesting across tasks, waits, queues, the summary maths,
the gateway's attempt/wait spans, and JobService saving + reading a timeline. No network, no database."""

import asyncio
from types import SimpleNamespace

import pytest

from app.common import tracing
from app.common.tracing import record_past, slot, span, to_rows, trace_job, wait
from app.domain.errors import ProviderRateLimited
from app.domain.schemas import JobTimeline, TimelineSpan
from app.integrations.llm.gateway import LlmGateway
from app.presentation.timeline_text import render
from app.services import job_service as js
from app.services.timeline import summarize, union_ms
from tests.fakes import FakeProvider
from tests.unit import test_jobs


@pytest.fixture(autouse=True)
def tracing_on():
    tracing.reset_tracing()
    tracing.setup_tracing()
    yield
    tracing.reset_tracing()


async def no_sleep(_seconds):
    pass


def by_name(rows: list[dict]) -> dict[str, dict]:
    return {r["name"]: r for r in rows}


# ---------- spans and the tree ----------

async def test_spans_nest_under_the_job_also_inside_gather_tasks():
    async def search(name):
        with span(f"search {name}", kind="http"):
            await asyncio.sleep(0.01)

    with trace_job("job research", job_id=7) as job:
        with span("discovery"):
            await asyncio.gather(search("openalex"), search("pubmed"))
    rows = by_name(to_rows(job.spans))
    assert set(rows) == {"job research", "discovery", "search openalex", "search pubmed"}
    root = rows["job research"]
    assert root["parent_id"] is None and root["start_ms"] == 0 and root["attrs"]["job_id"] == 7
    assert rows["discovery"]["parent_id"] == root["span_id"]
    # tasks made by gather copy the context: their spans still find "discovery" as their parent
    assert rows["search openalex"]["parent_id"] == rows["discovery"]["span_id"]
    assert rows["search pubmed"]["kind"] == "http"
    assert rows["search pubmed"]["duration_ms"] >= 9


async def test_only_watched_traces_are_kept():
    with span("a web request, not a job"):
        pass
    assert tracing._collector._spans == {}                # dropped: nothing piles up in memory
    with trace_job("job index") as job:
        pass
    assert [s.name for s in job.spans] == ["job index"]
    assert tracing._collector._spans == {}                # taken: the collector forgets it


async def test_without_setup_tracing_spans_cost_nothing():
    tracing.reset_tracing()
    with trace_job("job research") as job:
        with span("discovery"):
            await wait(no_sleep, 3, "retry backoff")
    assert job.spans == []


async def test_a_failing_block_marks_its_span_as_an_error():
    with trace_job("job research") as job:
        with pytest.raises(ValueError), span("screening"):
            raise ValueError("bad batch")
    row = by_name(to_rows(job.spans))["screening"]
    assert row["status"] == "error" and "bad batch" in row["attrs"]["error"]


async def test_waits_and_slow_queue_slots_become_spans():
    gate = asyncio.Semaphore(1)

    async def worker(name):
        async with slot(gate, "screening slot"):
            with span(name, kind="llm"):
                await asyncio.sleep(0.03)

    with trace_job("job research") as job:
        await wait(no_sleep, 4.0, "retry backoff", provider="groq")
        await asyncio.gather(worker("first"), worker("second"))
    rows = to_rows(job.spans)
    waits = [r for r in rows if r["kind"] == "wait"]
    assert [w["name"] for w in waits] == ["wait: retry backoff"]
    assert waits[0]["attrs"] == {"seconds": 4.0, "provider": "groq"}
    queued = [r for r in rows if r["kind"] == "queue"]
    assert len(queued) == 1 and queued[0]["name"] == "queue: screening slot"   # only the one that had to wait
    assert queued[0]["duration_ms"] >= 25


async def test_record_past_adds_a_span_that_already_happened():
    import time
    with trace_job("job index") as job:
        started = time.time_ns() - 2_000_000_000
        record_past("wait: embedding quota pacing", "wait", started)
    row = by_name(to_rows(job.spans))["wait: embedding quota pacing"]
    assert 1900 <= row["duration_ms"] <= 2600 and row["kind"] == "wait"


# ---------- the gateway on the timeline ----------

async def test_the_gateway_shows_each_attempt_and_the_wait_between_them():
    provider = FakeProvider("groq", [ProviderRateLimited("groq", "429", status=429, retry_after=7), "hello"])
    gateway = LlmGateway([provider], sleep=no_sleep)
    with trace_job("job research") as job:
        await gateway.complete([{"role": "user", "content": "hi"}], purpose="screen")
    rows = to_rows(job.spans)
    names = [r["name"] for r in rows]
    assert names == ["job research", "llm screen", "groq #1", "wait: rate limit (Retry-After)", "groq #2"]
    call, first, pause, second = rows[1:]
    assert call["kind"] == "llm" and first["kind"] == "attempt" and pause["kind"] == "wait"
    assert first["parent_id"] == call["span_id"] and pause["parent_id"] == call["span_id"]
    assert first["status"] == "error" and second["status"] == "ok"
    assert pause["attrs"]["seconds"] == 7
    assert second["attrs"]["input_tokens"] > 0 and second["attrs"]["provider"] == "groq"


# ---------- the summary maths ----------

def test_union_counts_overlapping_time_once():
    assert union_ms([]) == 0
    assert union_ms([(0, 10), (5, 15)]) == 15            # overlap
    assert union_ms([(0, 10), (20, 30)]) == 20           # a gap
    assert union_ms([(0, 30), (5, 10), (12, 14)]) == 30  # nested
    assert union_ms([(0, 10), (10, 20)]) == 20           # touching


def s(span_id, parent, name, kind, start, ms, status="ok", **attrs):
    return TimelineSpan(span_id=span_id, parent_id=parent, name=name, kind=kind, start_ms=start,
                        duration_ms=ms, status=status, attrs=attrs)


SPANS = [
    s("r", None, "job research", "job", 0, 10_000),
    s("d", "r", "discovery", "stage", 0, 4_000),
    s("h1", "d", "GET openalex", "http", 0, 3_000),
    s("h2", "d", "GET pubmed", "http", 1_000, 3_000),          # overlaps h1: http = 4 s, not 6 s
    s("sc", "r", "screening", "stage", 4_000, 6_000),
    s("l", "sc", "llm screen", "llm", 4_000, 6_000),
    s("a1", "l", "groq #1", "attempt", 4_000, 1_000, "error"),
    s("w", "l", "wait: retry backoff", "wait", 5_000, 2_000),
    s("a2", "l", "groq #2", "attempt", 7_000, 2_500, input_tokens=900, output_tokens=100),
]


def test_summary_says_where_the_time_went():
    summary = summarize(SPANS)
    assert summary.total_ms == 10_000
    assert summary.http_ms == 4_000
    assert summary.llm_ms == 3_500                      # the attempts only, not the wait inside the llm span
    assert summary.wait_ms == 2_000
    assert summary.other_ms == 10_000 - 9_500          # nothing at all was going on for 0.5 s
    assert (summary.llm_calls, summary.llm_attempts, summary.failed_attempts) == (1, 2, 1)
    assert [(st.label, st.ms) for st in summary.stages] == [("discovery", 4_000), ("screening", 6_000)]
    assert [(w.label, w.ms, w.count) for w in summary.waits] == [("retry backoff", 2_000, 1)]
    assert summary.slowest[0].name in ("GET openalex", "GET pubmed")
    assert summarize([]) is None


def test_the_terminal_waterfall():
    timeline = JobTimeline(job_id=42, kind="research", status="done", summary=summarize(SPANS), spans=SPANS)
    text = render(timeline, min_ms=0)
    assert "job 42 · research · done · 10.0s" in text
    assert "waiting: rate limits" in text and "retry backoff" in text
    assert "groq #1 ✗" in text                          # failed attempts are marked
    assert "░" in text                                  # a wait is drawn differently from work
    assert "(900+100 tokens)" in text
    empty = render(JobTimeline(job_id=43, kind="research", status="running"))
    assert "saved when the job ends" in empty


# ---------- JobService: save when the job ends, read it back ----------

class SpanRows(test_jobs.FakeJobRepository):
    SAVED: dict[int, list[dict]] = {}

    async def save_spans(self, job_id, rows):
        SpanRows.SAVED[job_id] = rows

    async def spans(self, job_id, limit=5000):
        return [SimpleNamespace(**row) for row in SpanRows.SAVED.get(job_id, [])]


class TracedResearch(test_jobs.FakeResearch):
    async def research(self, topic, user_id, progress=None, *, index=True, papers=None):
        with span("discovery"):
            await wait(no_sleep, 1.5, "retry backoff")
        return await super().research(topic, user_id, progress, index=index, papers=papers)


@pytest.fixture
def jobs(monkeypatch):
    test_jobs.ROWS.clear()
    SpanRows.SAVED.clear()
    monkeypatch.setattr(js, "JobRepository", SpanRows)
    monkeypatch.setattr(js, "LlmCallRepository", test_jobs.FakeUsage)
    return test_jobs.service()


async def test_a_finished_job_saves_its_timeline_and_the_api_reads_it(jobs):
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    await jobs.run(job.id, TracedResearch())
    names = [r["name"] for r in SpanRows.SAVED[job.id]]
    assert names == ["job research", "discovery", "wait: retry backoff"]
    timeline = await jobs.timeline(job.id, user_id=1)
    assert timeline.status == "done" and timeline.summary.wait_ms >= 0
    assert [st.label for st in timeline.summary.stages] == ["discovery"]
    with pytest.raises(js.NotFoundError):                 # another user's job: missing, as everywhere
        await jobs.timeline(job.id, user_id=2)


async def test_a_failed_job_still_saves_its_timeline_marked_as_failed(jobs):
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    await jobs.run(job.id, test_jobs.FakeResearch(error=RuntimeError("boom")))
    root = SpanRows.SAVED[job.id][0]
    assert root["name"] == "job research" and root["status"] == "error"
    assert (await jobs.get(job.id, user_id=1)).status == "failed"


async def test_a_broken_timeline_save_never_changes_the_jobs_result(jobs, monkeypatch):
    async def broken(self, job_id, rows):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(SpanRows, "save_spans", broken)
    job = await jobs.submit("research", {"topic": "creatine"}, user_id=1)
    await jobs.run(job.id, TracedResearch())
    assert (await jobs.get(job.id, user_id=1)).status == "done"


# ---------- long waits are announced in the job's progress ----------

async def test_a_long_wait_is_announced_and_a_short_one_is_not():
    from app.common.progress import progress_scope
    said = []

    async def say(message):
        said.append(message)
    await wait(no_sleep, 30, "rate limit (Retry-After)")         # outside a job: nobody to tell
    with progress_scope(say):
        await wait(no_sleep, 2, "retry backoff")                  # too short to mention
        await wait(no_sleep, 18, "rate limit (Retry-After)", provider="groq")
    assert said == ["waiting 18s: rate limit (Retry-After)"]
