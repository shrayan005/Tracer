"""Embedding cache against the real Postgres in WSL: stored across runs, concurrent writers don't collide.
Rows written here use a unique test model name and are deleted afterwards."""

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.integrations.embeddings.cached import CachedEmbedder, MemoryCache
from app.repositories.models import EmbeddingCacheEntry

pytestmark = pytest.mark.integration


class FakeInner:
    dimensions = 768

    def __init__(self, model):
        self.model, self.name = model, f"{model}:768"
        self.calls = 0

    async def embed(self, texts, task):
        self.calls += 1
        await asyncio.sleep(0.01)
        return [[(i + 1) / 1000.0] * self.dimensions for i, _ in enumerate(texts)]


@pytest.fixture
async def db():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    model = f"test-embed-{uuid.uuid4().hex[:8]}"

    @asynccontextmanager
    async def unit_of_work():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
            await session.commit()

    yield unit_of_work, model
    async with unit_of_work() as session:
        await session.execute(delete(EmbeddingCacheEntry).where(EmbeddingCacheEntry.model == model))
    await engine.dispose()


async def count(unit_of_work, model):
    async with unit_of_work() as session:
        return await session.scalar(select(func.count()).where(EmbeddingCacheEntry.model == model))


async def test_vectors_are_stored_and_a_second_run_makes_no_api_call(db):
    unit_of_work, model = db
    texts = [f"Creatine paper {i}\nabstract" for i in range(60)]
    first_inner = FakeInner(model)
    first = await CachedEmbedder(first_inner, unit_of_work, memory=MemoryCache(10)).embed(texts, "document")
    assert first_inner.calls == 1 and await count(unit_of_work, model) == 60

    second_inner = FakeInner(model)                               # a new run, empty memory
    second = CachedEmbedder(second_inner, unit_of_work, memory=MemoryCache(10))
    again = await second.embed(texts, "document")
    assert second_inner.calls == 0 and second.stats["db_hits"] == 60
    assert [round(a[0], 5) for a in again] == [round(f[0], 5) for f in first]   # float32 in pgvector


async def test_two_runs_writing_the_same_texts_at_once_both_succeed(db):
    unit_of_work, model = db
    texts = [f"same text {i}" for i in range(20)]
    a, b = (CachedEmbedder(FakeInner(model), unit_of_work, memory=MemoryCache(10)) for _ in range(2))
    out_a, out_b = await asyncio.gather(a.embed(texts, "query"), b.embed(texts, "query"))
    assert len(out_a) == len(out_b) == 20
    assert a.stats["db_errors"] == b.stats["db_errors"] == 0     # ON CONFLICT DO NOTHING: no unique violation
    assert await count(unit_of_work, model) == 20
