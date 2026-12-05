"""'ideas' jobs in the worker (job_service.run): research ideas are made, the job's topic is set, no preparing."""

from tests.unit.test_jobs import PreparingResearch, fakes, service  # noqa: F401 (fixture)


class FakeIdeas:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    async def generate(self, topic_id, user_id, progress, *, refresh=False):
        self.calls.append((topic_id, user_id, refresh))
        await progress("proposing studies...")
        if self.error:
            raise self.error


async def test_an_ideas_job_makes_ideas_and_never_prepares_the_topic():
    s, ideas = service(), FakeIdeas()
    job = await s.submit("ideas", {"topic_id": 119, "refresh": True}, user_id=1)
    await s.run(job.id, PreparingResearch(), ideas=ideas)      # PreparingResearch fails if prepare() is called
    done = await s.get(job.id, user_id=1)
    assert done.status == "done" and done.topic_id == 119 and ideas.calls == [(119, 1, True)]
    assert [p.message for p in done.progress] == ["proposing studies..."]


async def test_an_ideas_job_without_the_service_or_with_an_error_fails():
    s = service()
    job = await s.submit("ideas", {"topic_id": 119}, user_id=1)
    await s.run(job.id, PreparingResearch())
    assert (await s.get(job.id, user_id=1)).status == "failed"
    job = await s.submit("ideas", {"topic_id": 119}, user_id=1)
    await s.run(job.id, PreparingResearch(), ideas=FakeIdeas(RuntimeError("boom")))
    failed = await s.get(job.id, user_id=1)
    assert failed.status == "failed" and "boom" not in (failed.error or "")         # internal errors stay in the log
