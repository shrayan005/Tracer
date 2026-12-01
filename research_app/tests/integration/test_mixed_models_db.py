"""Two embedding models in one paper_chunks table (real Postgres + pgvector): the column takes any size, a search
compares only the current model's vectors (a 384-dim question never meets 768-dim rows), readiness counts only
those, and re-indexing finds the papers another model made."""

from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.models import Paper
from app.repositories.paper_repository import PaperRepository
from app.services.chunking import Passage
from app.services.retrieval_service import RetrievalService

GEMINI, LOCAL = "gemini-embedding-001:768|chunker-1", "BAAI/bge-small-en-v1.5:384|chunker-1"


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


def unit(size: int, hot: int) -> list[float]:
    v = [0.0] * size
    v[hot] = 1.0
    return v


class Fixed:
    """An embedder whose question vector points at dimension 0 (so passages hot on 0 are the closest)."""
    def __init__(self, size):
        self.size = size

    async def embed(self, texts, task):
        return [unit(self.size, 0) for _ in texts]


async def test_two_models_share_the_table_and_a_search_sees_only_its_own(session):
    papers = PaperRepository(session)
    old = await papers.add(Paper(title="Indexed with Gemini"))
    new = await papers.add(Paper(title="Indexed with bge-small"))
    chunks = ChunkRepository(session)
    await chunks.replace(old.id, [Passage("results", "Results", 0, "creatine dose 5 g a day")], [unit(768, 0)], GEMINI)
    await chunks.replace(new.id, [Passage("results", "Results", 0, "creatine dose 3 g a day"),
                                  Passage("methods", "Methods", 1, "twelve weeks of training")],
                         [unit(384, 0), unit(384, 1)], LOCAL)

    @asynccontextmanager
    async def uow():
        yield session

    local = RetrievalService(uow, Fixed(384), index_version=LOCAL)
    hits = await local.search("zzz", [old.id, new.id])              # no keyword match: meaning search only
    assert [h.paper_id for h in hits] == [new.id, new.id]           # the Gemini row is never compared
    assert await local.indexed([old.id, new.id]) == (1, 2)          # the old paper must be prepared again

    keyword = await local.search("creatine dose", [old.id, new.id])
    assert {h.paper_id for h in keyword} == {old.id, new.id}        # keywords still find every passage
    stale = await chunks.stale(LOCAL)                                # what `cli reindex` embeds again
    assert old.id in stale and new.id not in stale
