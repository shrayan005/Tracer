"""
An uploaded PDF rated like a searched paper (research_service.add_paper) against the real Postgres
(rolled back): a real PDF through the real upload job, with fake LLM steps (screening, summary, analysis).
"""

import asyncio
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.schemas import (Finding, PaperScreening, PaperSummary, ResearchPlan, SummarizedPaper,
                                TrustAssessment)
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.repositories.document_repository import DocumentRepository
from app.repositories.job_repository import JobRepository
from app.repositories.models import Document, Paper
from app.repositories.paper_repository import PaperRepository
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.extraction_service import ExtractionService
from app.services.index_service import IndexService
from app.services.reading_service import ReadOutcome, Reading
from app.services.research_service import ResearchService
from app.services.upload_processor import UploadProcessor
from app.services.upload_service import UploadService
from tests.integration.test_upload_processor import FakeEmbedder, FakeGateway, make_pdf

pytestmark = pytest.mark.integration

PLAN = ResearchPlan(field="sports science", is_biomedical=True, is_cs_math_physics=False,
                    research_brief="How the triceps brachii produces elbow extension force.", queries=["triceps"])
TRUST = TrustAssessment(level=4, label="moderate", reasons=["peer reviewed"])


@pytest.fixture
async def session():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        db = AsyncSession(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        yield db
        await db.close()
        await transaction.rollback()
    await engine.dispose()


class FakeScreener:
    def __init__(self, fail=False):
        self.fail, self.briefs = fail, []

    async def screen(self, brief, papers, protect=None):
        self.briefs.append(brief)
        return {} if self.fail else {0: PaperScreening(id=0, relevance=8, reason="measures triceps EMG and force",
                                                       study_type="lab_experiment")}


class FakeSummarizer:
    """A PaperReader: one reading (summary half shown here; the analysis half is the synthesis fake's)."""

    async def read(self, papers, *, refresh=False):
        return ReadOutcome(readings={pid: Reading(SummarizedPaper(
            based_on="full text" if text is not None else "abstract", summary=PaperSummary(
                tldr="Triceps EMG rose with force.", objective="To relate EMG to force.", methods="Ten men, EMG.",
                key_findings=[Finding(statement="EMG rose with force")], why_relevant="")), None)
            for pid, (_, text) in papers.items()})


class FakeSynthesis:
    def __init__(self):
        self.analysed, self.runs = [], 0

    async def analyse(self, topic_id, field, papers, refresh=False, progress=None):
        self.analysed += [p.paper_id for p in papers]
        assert papers[0].text is not None                      # analysed from its FULL text
        return {}, []

    async def run(self, topic_id, brief, field, papers, refresh=False, progress=None):
        self.runs += 1
        return []


@pytest.fixture
async def world(session, tmp_path):
    ana = await UserRepository(session).get_or_create("ana-rating@example.com")
    topics, papers = TopicRepository(session), PaperRepository(session)
    topic = await topics.create("triceps force", user_id=ana.id)
    for rank in (1, 2):                                        # the topic's two searched papers
        paper = await papers.add(Paper(title=f"Searched paper {rank}", year=2020, authors=["Lo, B."],
                                       abstract="An abstract."))
        await topics.link_paper(topic.id, paper.id, [])
        await topics.save_screening(topic.id, paper.id, relevance=9, reason="r", study_type="lab_experiment")
        await topics.save_selection(topic.id, paper.id, rank=rank, score=0.8, score_parts={},
                                    trust=TRUST.model_dump(), summary=None)
    await topics.save_run(topic.id, plan=PLAN.model_dump(), run_stats={
        "field_family": "sport_biomechanics", "sources_used": [], "counts": {}, "timings_s": {}, "warnings": []})
    storage = LocalFileStorage(tmp_path)

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()

    def research(screener=None, synthesis=None):
        return ResearchService(None, screener or FakeScreener(), FakeSummarizer(), unit_of_work, synthesis=synthesis)

    async def upload(research_service, filename="study.pdf"):
        data = make_pdf()
        sha = sha256_of(data)
        await storage.save(make_key(sha, "pdf"), data)
        documents = DocumentRepository(session)
        document = await documents.add(Document(sha256=sha, storage_key=make_key(sha, "pdf"),
                                                content_type="application/pdf", size_bytes=len(data), origin="upload"))
        await documents.link_user(ana.id, document.id, filename)
        messages = []

        async def say(message):
            messages.append(message)
        processor = UploadProcessor(ExtractionService(storage, unit_of_work), FakeGateway(),
                                    IndexService(unit_of_work, FakeEmbedder()), unit_of_work, research=research_service)
        paper_id = await processor.process(ana.id, topic.id, document.id, filename, say)
        return paper_id, messages
    return ana, topic, research, upload, unit_of_work, storage


async def test_upload_is_rated_ranked_and_reported_like_a_searched_paper(world):
    ana, topic, research, upload, _, _ = world
    screener, synthesis = FakeScreener(), FakeSynthesis()
    service = research(screener, synthesis)
    paper_id, messages = await upload(service, filename="jocmr-10-290.pdf")

    assert screener.briefs == [PLAN.research_brief]           # judged against THIS topic's question
    assert synthesis.analysed == [paper_id] and synthesis.runs == 0   # topic never analysed: no connections run
    report = await service.load(topic.id, ana.id)
    assert [p.rank for p in report.papers] == [1, 2, 3]        # after the searched papers
    mine = report.papers[2]
    assert mine.paper_id == paper_id and mine.uploaded and mine.filename == "jocmr-10-290.pdf"
    assert mine.relevance == 8 and mine.study_type == "lab_experiment" and mine.trust.level >= 1
    assert mine.summary.based_on == "full text" and mine.summary.summary.tldr == "Triceps EMG rose with force."
    assert mine.summary.summary.why_relevant == "measures triceps EMG and force"    # THIS topic's screening reason
    assert not any(p.uploaded for p in report.papers[:2])
    assert "added as paper #3 (relevance 8/10)" in messages


async def test_an_analysed_topic_gets_its_connections_redone(session, world):
    _, topic, research, upload, _, _ = world
    await TopicRepository(session).save_synthesis(topic.id, connections=[], gaps=None, flags=[])
    synthesis = FakeSynthesis()
    await upload(research(synthesis=synthesis))
    assert synthesis.runs == 1                                 # connections + gaps now include the upload


async def test_rating_failure_keeps_the_upload_usable(session, world):
    ana, topic, research, upload, _, _ = world
    paper_id, messages = await upload(research(FakeScreener(fail=True)))
    assert any(m.startswith("could not rate and summarise it yet") for m in messages)
    report = await research().load(topic.id, ana.id)
    assert [p.rank for p in report.papers] == [1, 2]           # not ranked ...
    assert await session.get(Paper, paper_id) is not None      # ... but it is there, readable and askable
    assert await research().add_paper(topic.id, ana.id, paper_id) == []   # a later try rates it
    assert [p.rank for p in (await research().load(topic.id, ana.id)).papers] == [1, 2, 3]
    assert await research().add_paper(topic.id, ana.id, paper_id) == []   # already ranked: nothing to do


async def test_removing_a_rated_upload_drops_its_connections(session, world):
    ana, topic, research, upload, unit_of_work, storage = world
    paper_id, _ = await upload(research())
    others = [p.paper_id for p in (await research().load(topic.id, ana.id)).papers if p.paper_id != paper_id]
    member = lambda pid: {"paper": pid, "claim": 0, "stance": "supports"}            # noqa: E731
    await TopicRepository(session).save_synthesis(topic.id, flags=[], gaps=None, connections=[
        {"members": [member(others[0]), member(paper_id)]},                         # used the upload
        {"members": [member(others[0]), member(others[1])]}])                       # didn't
    document_id = (await DocumentRepository(session).for_paper(paper_id))[0].id
    job = await JobRepository(session).create(user_id=ana.id, kind="upload",
                                              params={"topic_id": topic.id, "document_id": document_id})
    await JobRepository(session).finish(job.id, topic.id)

    await UploadService(storage, unit_of_work, None, max_bytes=10_000_000, max_per_user=50).remove(
        ana.id, topic.id, document_id)
    synthesis = await TopicRepository(session).get_synthesis(topic.id)
    assert [[m["paper"] for m in c["members"]] for c in synthesis.connections] == [others]
    assert [link.rank for link, _ in await TopicRepository(session).selected(topic.id)] == [1, 2]



class GatedScreener(FakeScreener):
    """Holds the n-th call in its (slow, LLM) screening step until the test lets it go: so a second add_paper is
    already past its start while the first one has not saved its rank yet."""

    def __init__(self, calls: int = 2):
        super().__init__()
        self.calls = 0
        self.arrived = [asyncio.Event() for _ in range(calls)]
        self.go = [asyncio.Event() for _ in range(calls)]

    async def screen(self, brief, papers, protect=None):
        n, self.calls = self.calls, self.calls + 1
        self.arrived[n].set()
        await self.go[n].wait()
        return await super().screen(brief, papers, protect)


async def add_at_once(service, topic_id, user_id, paper_ids):
    """Two add_paper calls that both start (read the topic) before either saves. They share the test's one
    session, so they are let go to save one at a time."""
    screener = service.screener
    first = asyncio.create_task(service.add_paper(topic_id, user_id, paper_ids[0]))
    await screener.arrived[0].wait()
    second = asyncio.create_task(service.add_paper(topic_id, user_id, paper_ids[1]))
    await screener.arrived[1].wait()
    screener.go[0].set()
    await first
    screener.go[1].set()
    await second


async def new_paper(session, topic_id, title):
    paper = await PaperRepository(session).add(Paper(title=title, year=2024, authors=["Ng, C."], abstract="Text."))
    await TopicRepository(session).link_paper(topic_id, paper.id, [])
    return paper.id


async def test_two_papers_added_at_once_get_different_ranks(session, world):
    """The race fixed 11 Dec 2026: the rank was read BEFORE the LLM steps, so an upload that started while another
    was being screened read the same last rank (2) and both were saved as #3."""
    ana, topic, research, _, _, _ = world
    a, b = await new_paper(session, topic.id, "Upload A"), await new_paper(session, topic.id, "Upload B")
    service = research(GatedScreener())
    await add_at_once(service, topic.id, ana.id, [a, b])
    ranks = {p.paper_id: p.rank for p in (await service.load(topic.id, ana.id)).papers}
    assert ranks[a] == 3 and ranks[b] == 4


async def test_the_same_paper_added_twice_at_once_is_ranked_once(session, world):
    """The same PDF uploaded twice into a topic: both runs pass the "already ranked?" check at their start. Now the
    rank is read at save time, the second would see the first's #3 and re-rank the paper #4 (a gap) without the
    second check at save time."""
    ana, topic, research, _, _, _ = world
    a = await new_paper(session, topic.id, "Upload A")
    service = research(GatedScreener())
    await add_at_once(service, topic.id, ana.id, [a, a])
    assert [p.rank for p in (await service.load(topic.id, ana.id)).papers] == [1, 2, 3]
