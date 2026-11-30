"""
One reading per paper, stored and REUSED across topics (30 Nov 2026), against the real Postgres (rolled back):
PaperReader + paper_analyses.summary, with the real ReadingService over a fake LLM provider (counts the calls).
"""

import json
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.errors import ProviderRejected
from app.domain.schemas import PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.repositories.analysis_repository import AnalysisRepository
from app.repositories.models import Paper
from app.repositories.paper_repository import PaperRepository
from app.services.analysis_service import ANALYSIS_VERSION
from app.services.fulltext_context import paper_text
from app.services.reading_service import PaperReader, ReadingService, is_current, topic_summary
from tests.fakes import FakeProvider

pytestmark = pytest.mark.integration

SOURCE = ("Ten untrained women trained for four weeks. Peak torque increased after training (p = 0.040). "
          "Participants were randomly assigned to the two groups. The authors declare no conflict of interest.")
FACT_NAMES = ("control_group", "randomized", "blinded", "statistics_reported", "effect_sizes",
              "conflicts_declared", "data_available")


def reading_json(tldr="Training raised peak torque.", randomized=None) -> str:
    appraisal = {"sample_size": 10, "sample_size_quote": "Ten untrained women trained for four weeks",
                 "sex": "female", "duration": "under 3 months",
                 **{n: {"value": "not reported", "quote": None} for n in FACT_NAMES}}
    if randomized:
        appraisal["randomized"] = randomized
    claim = {"outcome": "peak torque", "factor": "training (before vs after)", "population": "10 untrained women",
             "direction": "increase", "magnitude": "p = 0.040", "statement": "Peak torque increased (p = 0.040).",
             "quote": "Peak torque increased after training (p = 0.040)"}
    return json.dumps({"tldr": tldr, "objective": "o", "methods": "m", "limitations": [], "claims": [claim],
                       "appraisal": appraisal})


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


def make_reader(session, script):
    provider = FakeProvider("a", script)

    async def no_sleep(_s):
        pass

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()
    return PaperReader(ReadingService(LlmGateway([provider], max_retries=0, sleep=no_sleep)), unit_of_work), provider


async def add_paper(session, title="Training study") -> tuple[int, PaperRecord]:
    paper = await PaperRepository(session).add(Paper(title=title, year=2020, abstract=SOURCE))
    return paper.id, PaperRecord(source="db", title=title, abstract=SOURCE)


async def test_a_paper_read_for_one_topic_is_not_sent_again_for_another(session):
    pid, record = await add_paper(session)
    reader, provider = make_reader(session, [reading_json()])
    first = await reader.read({pid: (record, None)})                 # topic A
    assert provider.calls == 1 and first.reused == set()
    row = await AnalysisRepository(session).get(pid)
    assert row.version == ANALYSIS_VERSION and row.summary["summary"]["tldr"] == "Training raised peak torque."
    assert row.summary["summary"]["why_relevant"] == ""             # stored WITHOUT any topic's reason

    second = await reader.read({pid: (record, None)})                # topic B: same paper
    assert provider.calls == 1 and second.reused == {pid}            # no LLM call
    again = second.readings[pid]
    assert again.summary.summary.tldr == "Training raised peak torque."
    assert again.analysis.analysis.claims[0].outcome == "peak torque"
    assert topic_summary(again.summary, "about torque").summary.why_relevant == "about torque"
    assert again.summary.summary.why_relevant == ""                  # the per-topic copy doesn't touch it


async def test_a_new_prompt_version_or_a_new_full_text_reads_again(session):
    pid, record = await add_paper(session)
    reader, provider = make_reader(session, [reading_json(), reading_json(tldr="v2"), reading_json(tldr="ft")])
    await reader.read({pid: (record, None)})
    row = await AnalysisRepository(session).get(pid)
    row.version = "r0-oldprompt"                                    # made with an older prompt
    await session.flush()
    out = await reader.read({pid: (record, None)})
    assert provider.calls == 2 and out.reused == set() and out.readings[pid].summary.summary.tldr == "v2"

    text = paper_text([("methods", "Methods", SOURCE)])               # the full text appeared since
    out = await reader.read({pid: (record, text)})
    assert provider.calls == 3 and out.readings[pid].analysis.based_on == "full text"
    assert (await reader.read({pid: (record, text)})).reused == {pid}
    assert (await reader.read({pid: (record, None)})).reused == {pid}   # full text gone again: keep the better one


async def test_refresh_reads_again_and_keeps_proven_facts(session):
    pid, record = await add_paper(session)
    quoted = {"value": "yes", "quote": "Participants were randomly assigned to the two groups"}
    reader, provider = make_reader(session, [reading_json(randomized=quoted), reading_json()])
    await reader.read({pid: (record, None)})
    out = await reader.read({pid: (record, None)}, refresh=True)
    assert provider.calls == 2 and out.reused == set()
    assert out.readings[pid].analysis.analysis.appraisal.randomized.value == "yes"   # a re-read never loses it


async def test_a_failed_read_keeps_the_older_stored_reading(session):
    pid, record = await add_paper(session)
    reader, provider = make_reader(session, [reading_json(tldr="old"), ProviderRejected("a", "bad request")])
    await reader.read({pid: (record, None)})
    out = await reader.read({pid: (record, None)}, refresh=True)
    assert out.warnings == ["could not read: Training study"] and out.failed == {pid}
    assert out.readings[pid].summary.summary.tldr == "old"


async def test_saving_an_analysis_alone_clears_a_summary_of_another_version(session):
    pid, record = await add_paper(session)
    reader, _ = make_reader(session, [reading_json()])
    reading = (await reader.read({pid: (record, None)})).readings[pid]
    repo = AnalysisRepository(session)
    await repo.save(pid, reading.analysis, ANALYSIS_VERSION)               # same version (a code re-check): kept
    assert (await repo.get(pid)).summary is not None
    await repo.save(pid, reading.analysis, "r9-other")                       # another version: never reuse it
    row = await repo.get(pid)
    assert row.summary is None
    assert not is_current(row.version, row.based_on, False, False)


def test_reuse_rules():
    assert is_current(ANALYSIS_VERSION, "abstract", True, has_text=False)
    assert not is_current(ANALYSIS_VERSION, "abstract", True, has_text=True)       # full text appeared
    assert is_current(ANALYSIS_VERSION, "full text", True, has_text=False)
    assert not is_current("6.8", "full text", True, has_text=True)                  # old prompt
    assert not is_current(ANALYSIS_VERSION, "full text", False, has_text=True)      # analysis without a summary
