"""The draft service: checks before a draft starts, statuses, ownership, and the worker's run_stage.
In-memory fakes: no database, no Redis, no LLM."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.domain.errors import (AllProvidersFailed, ConflictError, NotFoundError, NotReadyError,
                               QuotaExceededError)
from app.domain.schemas import DraftBrief, DraftOutline, OutlineSection, Readiness
from app.services import draft_service as ds
from app.services.draft_service import DraftService

ME, OTHER = 1, 2
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
DRAFTS: dict[int, SimpleNamespace] = {}


class FakeDraftRepository:
    def __init__(self, session):
        pass

    async def create(self, *, user_id, topic_id, brief):
        d = SimpleNamespace(id=len(DRAFTS) + 1, user_id=user_id, topic_id=topic_id, brief=brief,
                            status="outlining", title=None, perspectives=[], outline=None, lead=[], sections=[],
                            references=[], stats={}, job_id=None, error=None, created_at=NOW, updated_at=NOW)
        DRAFTS[d.id] = d
        return d

    async def get(self, draft_id):
        return DRAFTS.get(draft_id)

    async def list_for_topic(self, user_id, topic_id):
        return [d for d in reversed(DRAFTS.values()) if d.user_id == user_id and d.topic_id == topic_id]

    async def update(self, draft_id, **fields):
        for k, v in fields.items():
            setattr(DRAFTS[draft_id], k, v)
        return DRAFTS[draft_id]

    async def delete(self, draft):
        DRAFTS.pop(draft.id)


class FakeTopicRepository:
    def __init__(self, session):
        pass

    async def get(self, topic_id):
        return SimpleNamespace(id=119, user_id=ME) if topic_id == 119 else None


@asynccontextmanager
async def fake_unit_of_work():
    yield object()


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    DRAFTS.clear()
    monkeypatch.setattr(ds, "DraftRepository", FakeDraftRepository)
    monkeypatch.setattr(ds, "TopicRepository", FakeTopicRepository)


class FakeJobs:
    def __init__(self, over_budget=False, fail_submit=False):
        self.over_budget, self.fail_submit, self.submitted, self.status = over_budget, fail_submit, [], "queued"

    async def check_budget(self, user_id):
        if self.over_budget:
            raise QuotaExceededError("your daily LLM budget is used up", retry_after=60)

    async def submit(self, kind, params, user_id):
        if self.fail_submit:
            raise ConnectionError("redis is down")
        self.submitted.append((kind, params, user_id))
        return SimpleNamespace(id=40 + len(self.submitted))

    async def get(self, job_id, user_id):
        return SimpleNamespace(id=job_id, status=self.status, error="stopped: the worker was shut down")


class FakeResearch:
    async def load(self, topic_id, user_id=None):
        if topic_id == 5:
            raise NotReadyError("topic 5 has no research results yet")
        if topic_id != 119 or user_id != ME:
            raise NotFoundError(f"topic {topic_id} does not exist")


class FakeAsker:
    def __init__(self, prepared=8):
        self.prepared = prepared

    async def readiness(self, topic_id, user_id):
        return Readiness(papers=10, prepared=self.prepared, passages=self.prepared * 40)


class FakePipeline:
    def __init__(self, error=None, cancel=False):
        self.error, self.cancel, self.calls = error, cancel, []

    async def build_outline(self, draft_id, progress):
        await self._run(draft_id, "outline")

    async def write(self, draft_id, progress):
        await self._run(draft_id, "write")

    async def _run(self, draft_id, stage):
        self.calls.append((draft_id, stage))
        if self.cancel:
            raise asyncio.CancelledError()
        if self.error:
            raise self.error


def service(jobs=None, asker=None, pipeline=None) -> DraftService:
    return DraftService(fake_unit_of_work, jobs or FakeJobs(), FakeResearch(), asker or FakeAsker(),
                        pipeline or FakePipeline())


OUTLINE = DraftOutline(title="Creatine in older adults", sections=[OutlineSection(key="s1", heading="Muscle")])


async def no_progress(message):
    pass


# ---------- create ----------

async def test_create_saves_the_draft_and_queues_the_outline_stage():
    jobs = FakeJobs()
    info = await service(jobs).create(119, ME, DraftBrief(type="explainer", focus="women"))
    assert info.status == "outlining" and info.job_id == 41 and info.brief.type == "explainer"
    assert jobs.submitted == [("draft", {"draft_id": info.id, "topic_id": 119, "stage": "outline"}, ME)]


async def test_create_checks_ownership_results_and_readiness_first():
    with pytest.raises(NotFoundError):
        await service().create(404, ME, DraftBrief())
    with pytest.raises(NotFoundError):
        await service().create(119, OTHER, DraftBrief())           # another user's topic looks missing
    with pytest.raises(NotReadyError):
        await service().create(5, ME, DraftBrief())                # no results yet
    with pytest.raises(NotReadyError, match="prepare the topic for questions first"):
        await service(asker=FakeAsker(prepared=0)).create(119, ME, DraftBrief())
    assert DRAFTS == {}                                            # no row for any of them


async def test_only_one_busy_draft_per_topic():
    s = service()
    await s.create(119, ME, DraftBrief())
    with pytest.raises(ConflictError, match="already being outlined or written"):
        await s.create(119, ME, DraftBrief())
    DRAFTS[1].status = "outline_ready"                             # not busy any more: a second one may start
    assert (await s.create(119, ME, DraftBrief())).id == 2


async def test_over_budget_makes_no_row():
    with pytest.raises(QuotaExceededError):
        await service(FakeJobs(over_budget=True)).create(119, ME, DraftBrief())
    assert DRAFTS == {}


async def test_a_job_that_cannot_be_queued_marks_the_draft_failed():
    with pytest.raises(ConnectionError):
        await service(FakeJobs(fail_submit=True)).create(119, ME, DraftBrief())
    assert DRAFTS[1].status == "failed" and "could not start" in DRAFTS[1].error


# ---------- get / list / ownership ----------

async def test_another_users_draft_looks_missing():
    s = service()
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(NotFoundError):
        await s.get(info.id, OTHER)
    with pytest.raises(NotFoundError):
        await s.delete(info.id, OTHER)
    with pytest.raises(NotFoundError):
        await s.list(OTHER, 119)


async def test_list_is_newest_first_with_the_type():
    s = service()
    await s.create(119, ME, DraftBrief(type="policy_brief"))
    DRAFTS[1].status = "done"
    await s.create(119, ME, DraftBrief(type="explainer"))
    rows = await s.list(ME, 119)
    assert [(r.id, r.type) for r in rows] == [(2, "explainer"), (1, "policy_brief")]


async def test_a_draft_whose_job_died_shows_as_failed():
    jobs = FakeJobs()
    s = service(jobs)
    info = await s.create(119, ME, DraftBrief())
    jobs.status = "failed"                                         # the worker was stopped mid-run
    again = await s.get(info.id, ME)
    assert again.status == "failed" and "shut down" in again.error


# ---------- outline, write, rebuild, delete ----------

async def test_the_outline_can_be_edited_only_when_ready():
    s = service()
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(ConflictError):
        await s.update_outline(info.id, ME, OUTLINE)
    DRAFTS[info.id].status = "outline_ready"
    saved = await s.update_outline(info.id, ME, OUTLINE)
    assert saved.outline == OUTLINE and saved.title == "Creatine in older adults"


async def test_writing_starts_from_a_ready_outline_or_after_a_failed_write():
    jobs = FakeJobs()
    s = service(jobs)
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(ConflictError):                             # still outlining
        await s.start_writing(info.id, ME)
    DRAFTS[info.id].status = "failed"                              # failed WITHOUT an outline: rebuild first
    with pytest.raises(ConflictError):
        await s.start_writing(info.id, ME)
    DRAFTS[info.id].status, DRAFTS[info.id].outline = "failed", OUTLINE.model_dump()
    DRAFTS[info.id].error, DRAFTS[info.id].sections = "boom", [{"key": "s1", "heading": "old"}]
    DRAFTS[info.id].lead = [{"text": "old lead"}]
    written = await s.start_writing(info.id, ME)
    assert written.status == "writing" and written.error is None and written.lead == []
    # the retry keeps the sections the failed write finished: the pipeline writes only the others
    assert [x.key for x in written.sections] == ["s1"]
    assert jobs.submitted[-1] == ("draft", {"draft_id": info.id, "topic_id": 119, "stage": "write"}, ME)
    DRAFTS[info.id].status = "outline_ready"                       # a first write starts from nothing
    written = await s.start_writing(info.id, ME)
    assert written.sections == []


async def test_rebuild_and_delete_are_refused_while_busy():
    s = service()
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(ConflictError):
        await s.rebuild_outline(info.id, ME)
    with pytest.raises(ConflictError):
        await s.delete(info.id, ME)
    DRAFTS[info.id].status = "done"
    assert (await s.rebuild_outline(info.id, ME)).status == "outlining"
    DRAFTS[info.id].status = "failed"
    await s.delete(info.id, ME)
    assert DRAFTS == {}


async def test_write_checks_the_budget_before_changing_the_draft():
    s = service(FakeJobs(over_budget=True))
    await FakeDraftRepository(None).create(user_id=ME, topic_id=119, brief={})
    DRAFTS[1].status = "outline_ready"
    with pytest.raises(QuotaExceededError):
        await s.start_writing(1, ME)
    assert DRAFTS[1].status == "outline_ready"


# ---------- run_stage (the worker) ----------

async def test_run_stage_calls_the_pipeline():
    pipeline = FakePipeline()
    await service(pipeline=pipeline).run_stage(3, "outline", no_progress)
    await service(pipeline=pipeline).run_stage(3, "write", no_progress)
    assert pipeline.calls == [(3, "outline"), (3, "write")]


@pytest.mark.parametrize("error, message", [
    (RuntimeError("KeyError deep inside"), "something went wrong while writing the draft"),
    (AllProvidersFailed([]), "the AI service is busy"),
    (NotImplementedError(), "something went wrong while writing the draft"),
])
async def test_a_failing_stage_marks_the_draft_failed_and_re_raises(error, message):
    s = service(pipeline=FakePipeline(error=error))
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(type(error)):
        await s.run_stage(info.id, "write", no_progress)
    assert DRAFTS[info.id].status == "failed" and message in DRAFTS[info.id].error


async def test_a_cancelled_stage_marks_the_draft_failed_and_still_stops():
    s = service(pipeline=FakePipeline(cancel=True))
    info = await s.create(119, ME, DraftBrief())
    with pytest.raises(asyncio.CancelledError):
        await s.run_stage(info.id, "outline", no_progress)
    assert DRAFTS[info.id].status == "failed" and "took too long" in DRAFTS[info.id].error
