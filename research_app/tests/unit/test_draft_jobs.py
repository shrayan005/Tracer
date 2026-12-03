"""'draft' jobs in the worker (job_service.run): the stage runs, the job's topic is set, no topic preparing."""

import asyncio

import pytest

from tests.unit.test_jobs import ROWS, FakeResearch, PreparingResearch, fakes, service  # noqa: F401 (fixture)


class FakeDrafts:
    def __init__(self, error=None, cancel=False):
        self.error, self.cancel, self.calls = error, cancel, []

    async def run_stage(self, draft_id, stage, progress, **revise):
        self.calls.append((draft_id, stage, *revise.values()) if revise else (draft_id, stage))
        await progress(f"{stage}: working...")
        if self.cancel:
            raise asyncio.CancelledError()
        if self.error:
            raise self.error


PARAMS = {"draft_id": 3, "topic_id": 119, "stage": "outline"}


async def test_a_draft_job_runs_its_stage_and_never_prepares_the_topic():
    s, drafts = service(), FakeDrafts()
    job = await s.submit("draft", PARAMS, user_id=1)
    await s.run(job.id, PreparingResearch(), drafts=drafts)     # PreparingResearch fails if prepare() is called
    done = await s.get(job.id, user_id=1)
    assert done.status == "done" and done.topic_id == 119 and drafts.calls == [(3, "outline")]
    assert [p.message for p in done.progress] == ["outline: working..."]


async def test_a_failed_draft_stage_fails_the_job():
    s = service()
    job = await s.submit("draft", {**PARAMS, "stage": "write"}, user_id=1)
    await s.run(job.id, FakeResearch(), drafts=FakeDrafts(RuntimeError("no evidence")))
    # an unknown error's text goes to the log only; the job shows a reference (job_service hides raw errors)
    assert ROWS[job.id].status == "failed" and ROWS[job.id].error == f"Something went wrong (ref job {job.id})"


async def test_a_draft_job_cut_off_by_the_time_limit_still_stops():
    s = service()
    job = await s.submit("draft", PARAMS, user_id=1)
    with pytest.raises(asyncio.CancelledError):
        await s.run(job.id, FakeResearch(), drafts=FakeDrafts(cancel=True))
    assert ROWS[job.id].status == "failed" and "took too long" in ROWS[job.id].error


async def test_a_worker_without_drafts_fails_clearly():
    s = service()
    job = await s.submit("draft", PARAMS, user_id=1)
    await s.run(job.id, FakeResearch())
    assert "can't write drafts" in ROWS[job.id].error


async def test_a_revise_job_passes_the_section_and_the_instruction():
    s, drafts = service(), FakeDrafts()
    job = await s.submit("draft", {**PARAMS, "stage": "revise", "section": "s2", "instruction": "custom",
                                   "custom": "simpler"}, user_id=1)
    await s.run(job.id, FakeResearch(), drafts=drafts)
    assert drafts.calls == [(3, "revise", "s2", "custom", "simpler")]
    assert (await s.get(job.id, user_id=1)).status == "done"
