"""
Embedding cache (30 Nov 2026): the same text is embedded once, ever, not once per run.

Why: the screening gate kept its vectors only in memory, per service, so every research run embedded the
same papers again, and the Gemini embedding quota ran out. This wraps ANY Embedder, so callers (screening,
retrieval/Ask) don't change.

    key      sha256(model, dimensions, task type, normalised text): another model, size or task type
             (RETRIEVAL_DOCUMENT vs RETRIEVAL_QUERY) never reuses a vector
    memory   a small in-process LRU in front of the database (shared by every embedder in this process)
    database embedding_cache: looked up for the whole batch first; only the misses go to the API (still
             batched by the inner embedder), then stored with INSERT ... ON CONFLICT DO NOTHING (two runs
             embedding the same text at once both succeed; the first row wins)
    safe     a database error falls back to the API (lookup) or is only logged (store): the cache can make a
             call cheaper, never make it fail. API errors still reach the caller unchanged.

Not used for chunk indexing (dependencies.get_index_service): passages' vectors are already stored in
paper_chunks.embedding, and IndexService skips papers already indexed with the same version, so a second
copy here would only double the storage.
"""

import hashlib
import re
import unicodedata
from array import array
from collections import Counter, OrderedDict

from app.common.logging import get_logger
from app.integrations.embeddings.gemini import TASK_TYPES, Embedder, Task
from app.repositories.embedding_cache_repository import EmbeddingCacheRepository
from app.repositories.session import UnitOfWork

log = get_logger(__name__)
_SPACES = re.compile(r"\s+")


def normalise_text(text: str) -> str:
    """Same meaning, same key: Unicode NFC, runs of whitespace -> one space, trimmed. Case is kept."""
    return _SPACES.sub(" ", unicodedata.normalize("NFC", text)).strip()


def cache_key(model: str, dimensions: int, task_type: str, text: str) -> str:
    raw = "\x1f".join([model, str(dimensions), task_type, normalise_text(text)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class MemoryCache:
    """A bounded LRU of vectors (float32 arrays: ~3 KB each at 768 dims instead of ~25 KB as a list)."""

    def __init__(self, max_items: int = 5000):
        self.max_items = max_items
        self._items: OrderedDict[str, array] = OrderedDict()

    def get(self, key: str) -> list[float] | None:
        vector = self._items.get(key)
        if vector is None:
            return None
        self._items.move_to_end(key)
        return vector.tolist()

    def put(self, key: str, vector: list[float]) -> None:
        if self.max_items <= 0:
            return
        self._items[key] = array("f", vector)
        self._items.move_to_end(key)
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


_SHARED_MEMORY: dict[int, MemoryCache] = {}


def shared_memory(max_items: int) -> MemoryCache:
    """One in-process cache per size, shared by every CachedEmbedder (services are rebuilt per request/job)."""
    if max_items not in _SHARED_MEMORY:
        _SHARED_MEMORY[max_items] = MemoryCache(max_items)
    return _SHARED_MEMORY[max_items]


class CachedEmbedder:
    """An Embedder that answers from memory, then the database, and asks the inner embedder only for misses."""

    def __init__(self, inner: Embedder, unit_of_work: UnitOfWork, memory: MemoryCache | None = None,
                 repository=EmbeddingCacheRepository):
        self.inner, self.unit_of_work, self.repository = inner, unit_of_work, repository
        self.name, self.dimensions = inner.name, inner.dimensions
        self.model = getattr(inner, "model", inner.name)
        self.memory = memory if memory is not None else MemoryCache()
        self.stats: Counter = Counter()      # memory_hits / db_hits / api_texts / api_calls / db_errors

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]:
        if not texts:
            return []
        task_type = TASK_TYPES.get(task, str(task))
        keys = [cache_key(self.model, self.dimensions, task_type, t) for t in texts]
        found: dict[str, list[float]] = {}
        for key in dict.fromkeys(keys):
            vector = self.memory.get(key)
            if vector is not None:
                found[key] = vector
        self.stats["memory_hits"] += sum(k in found for k in keys)

        wanted = [k for k in dict.fromkeys(keys) if k not in found]
        if wanted:
            stored = await self._lookup(wanted)
            self.stats["db_hits"] += sum(k in stored for k in keys if k not in found)
            for key, vector in stored.items():
                self.memory.put(key, vector)
            found.update(stored)

        # one text per missing key (the first spelling of it), embedded in one call: the inner embedder batches
        misses: dict[str, str] = {}
        for key, text in zip(keys, texts):
            if key not in found and key not in misses:
                misses[key] = text
        if misses:
            self.stats["api_calls"] += 1
            self.stats["api_texts"] += len(misses)
            vectors = await self.inner.embed(list(misses.values()), task)     # API errors reach the caller
            new = dict(zip(misses, vectors, strict=True))
            for key, vector in new.items():
                self.memory.put(key, vector)
            found.update(new)
            await self._store(new, task_type)
        return [found[k] for k in keys]

    async def _lookup(self, keys: list[str]) -> dict[str, list[float]]:
        try:
            async with self.unit_of_work() as session:
                return await self.repository(session).get_many(keys)
        except Exception as e:                       # noqa: BLE001 - the cache must never fail a call
            self.stats["db_errors"] += 1
            log.warning("embedding cache lookup failed, embedding with the API: %s", e)
            return {}

    async def _store(self, vectors: dict[str, list[float]], task_type: str) -> None:
        rows = [{"key": key, "model": self.model, "dimensions": self.dimensions, "task_type": task_type,
                 "embedding": vector} for key, vector in vectors.items() if len(vector) == self.dimensions]
        try:
            async with self.unit_of_work() as session:
                await self.repository(session).add_many(rows)
        except Exception as e:                       # noqa: BLE001 - the vectors are still returned
            self.stats["db_errors"] += 1
            log.warning("embedding cache store failed (vectors still used): %s", e)
