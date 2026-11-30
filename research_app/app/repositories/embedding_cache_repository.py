"""Data access for embedding_cache: vectors kept across runs, so the same text is never embedded twice."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import EmbeddingCacheEntry

LOOKUP_CHUNK = 500                 # keys per SELECT ... WHERE key IN (...)


class EmbeddingCacheRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_many(self, keys: list[str]) -> dict[str, list[float]]:
        """{key: vector} for the keys that are stored (missing keys are simply left out)."""
        found: dict[str, list[float]] = {}
        unique = list(dict.fromkeys(keys))
        for start in range(0, len(unique), LOOKUP_CHUNK):
            rows = await self.session.execute(
                select(EmbeddingCacheEntry.key, EmbeddingCacheEntry.embedding)
                .where(EmbeddingCacheEntry.key.in_(unique[start:start + LOOKUP_CHUNK])))
            for key, vector in rows:
                found[key] = [float(v) for v in vector]        # pgvector gives a numpy array
        return found

    async def add_many(self, rows: list[dict]) -> None:
        """rows: {key, model, dimensions, task_type, embedding}. A key already stored (another run wrote it
        first, at the same moment) is skipped: INSERT ... ON CONFLICT DO NOTHING, so writers never collide."""
        if not rows:
            return
        await self.session.execute(insert(EmbeddingCacheEntry).values(rows)
                                   .on_conflict_do_nothing(index_elements=["key"]))
