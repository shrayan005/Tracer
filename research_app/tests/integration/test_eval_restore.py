"""Restoring a frozen eval case after a database rebuild, against the real Postgres (rolled back)."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.schemas import PaperRecord, TrustAssessment
from app.evals import cases as cases_module
from app.evals.cases import CasePaper, EvalCase, db_ids
from app.evals.restore import restore_case
from app.repositories.models import EMBEDDING_DIMENSIONS, Paper, PaperChunk
from app.repositories.paper_repository import PaperRepository

pytestmark = pytest.mark.integration
TEXT = "Ten older women took creatine for twelve weeks and their leg press strength rose more than placebo. " * 3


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


class CountingEmbedder:
    def __init__(self):
        self.texts = 0

    async def embed(self, texts, task):
        self.texts += len(texts)
        return [[0.2] * EMBEDDING_DIMENSIONS for _ in texts]


def case_paper(key, title, doi=None):
    return CasePaper(key=key, label=f"({title.split()[0]}, 2020)", study_type="randomized_controlled_trial",
                     base_trust=TrustAssessment(level=4, label="high", reasons=[]),
                     paper=PaperRecord(source="openalex", title=title, doi=doi, year=2020, abstract=TEXT),
                     sections=[("results", "Results", TEXT)])


async def test_restore_puts_papers_and_passages_back_and_is_reused_next_time(session, tmp_path, monkeypatch):
    monkeypatch.setattr(cases_module, "CASES_DIR", tmp_path)
    existing = await PaperRepository(session).add(Paper(title="Shared trial", doi="10.1/shared"))   # today's db
    case = EvalCase(name="demo", topic_id=1, topic="t", brief="b", field_family="general",
                    frozen_at=datetime.now(timezone.utc),
                    papers=[case_paper(9001, "Shared trial", doi="10.1/shared"), case_paper(9002, "Old pilot study")])

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()

    embedder = CountingEmbedder()
    first = await restore_case(case, unit_of_work, embedder, "test-version", say=lambda m: None)
    ids = db_ids(case)
    assert ids[9001] == existing.id                         # matched by DOI: the shared paper, not a copy
    assert ids[9002] not in (9002, existing.id)              # put back as a new paper
    assert first.papers == 2 and first.embedded > 0 and embedder.texts == first.embedded
    chunks = await session.scalar(select(func.count()).select_from(PaperChunk)
                                  .where(PaperChunk.paper_id.in_(list(ids.values()))))
    assert chunks == first.embedded

    again = await restore_case(case, unit_of_work, embedder, "test-version", say=lambda m: None)
    assert db_ids(case) == ids                              # same papers again (the old pilot has no DOI)
    assert again.embedded == 0 and again.reused_passages == 2 and embedder.texts == first.embedded


def test_without_a_restore_the_frozen_keys_are_used(tmp_path, monkeypatch):
    monkeypatch.setattr(cases_module, "CASES_DIR", tmp_path)
    case = EvalCase(name="never", topic_id=1, topic="t", brief="b", field_family="general",
                    frozen_at=datetime.now(timezone.utc), papers=[case_paper(5, "A study")])
    assert db_ids(case) == {5: 5}
