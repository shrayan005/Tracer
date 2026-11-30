"""Embedding cache: memory -> database -> API, only misses embedded. Fakes only: no network, no database."""

from contextlib import asynccontextmanager

import pytest

from app.domain.errors import ProviderRateLimited
from app.integrations.embeddings.cached import CachedEmbedder, MemoryCache, cache_key, normalise_text
from app.services.screening_service import ScreeningService
from app.integrations.llm.gateway import LlmGateway
from app.domain.schemas import PaperRecord
from tests.fakes import FakeProvider


class FakeInner:
    """Counts API calls; a text's vector is derived from the text and the task, so mix-ups show."""

    name, dimensions, model = "fake-embed:3", 3, "fake-embed"

    def __init__(self, fail=False):
        self.calls: list[tuple[str, list[str]]] = []
        self.fail = fail

    async def embed(self, texts, task):
        self.calls.append((task, list(texts)))
        if self.fail:
            raise ProviderRateLimited("gemini-embed", "quota used up", status=429)
        return [[float(len(t)), 1.0 if task == "query" else 0.0, float(sum(map(ord, t)) % 97)] for t in texts]


class FakeStore:
    """The embedding_cache table in a dict; `broken` makes every database call fail."""

    def __init__(self, broken=False):
        self.rows: dict[str, dict] = {}
        self.broken = broken
        self.lookups = 0

    @asynccontextmanager
    async def unit_of_work(self):
        if self.broken:
            raise OSError("connection refused")
        yield self

    def repository(self, _session):
        store = self

        class Repo:
            async def get_many(self, keys):
                store.lookups += 1
                return {k: store.rows[k]["embedding"] for k in keys if k in store.rows}

            async def add_many(self, rows):
                for row in rows:
                    store.rows.setdefault(row["key"], row)       # ON CONFLICT DO NOTHING
        return Repo()


def cached(inner, store, memory=None):
    return CachedEmbedder(inner, store.unit_of_work, memory=memory or MemoryCache(100), repository=store.repository)


def test_the_key_depends_on_model_dimensions_task_and_text_but_not_on_spacing():
    base = cache_key("gemini-embedding-001", 768, "RETRIEVAL_DOCUMENT", "Creatine  and\nstrength ")
    assert base == cache_key("gemini-embedding-001", 768, "RETRIEVAL_DOCUMENT", "Creatine and strength")
    assert len(base) == 64
    for other in [cache_key("text-embedding-004", 768, "RETRIEVAL_DOCUMENT", "Creatine and strength"),
                  cache_key("gemini-embedding-001", 1536, "RETRIEVAL_DOCUMENT", "Creatine and strength"),
                  cache_key("gemini-embedding-001", 768, "RETRIEVAL_QUERY", "Creatine and strength"),
                  cache_key("gemini-embedding-001", 768, "RETRIEVAL_DOCUMENT", "creatine and strength")]:
        assert other != base
    assert normalise_text("  a\t\tb \n") == "a b"


async def test_second_run_makes_no_api_call_even_with_a_cold_memory():
    store, inner = FakeStore(), FakeInner()
    texts = [f"paper {i}\nabstract {i}" for i in range(60)]
    first = await cached(inner, store).embed(texts, "document")
    assert len(inner.calls) == 1 and len(inner.calls[0][1]) == 60        # one batched call for the misses
    second_run = cached(inner, store)                                     # a new process: empty memory
    again = await second_run.embed(texts, "document")
    assert len(inner.calls) == 1                                          # 0 API calls the second time
    assert second_run.stats["db_hits"] == 60 and second_run.stats["api_texts"] == 0
    assert again == first


async def test_only_the_misses_are_embedded_and_order_and_duplicates_are_kept():
    store, inner = FakeStore(), FakeInner()
    embedder = cached(inner, store)
    await embedder.embed(["a", "b"], "document")
    out = await embedder.embed(["c", "a", "c", "d"], "document")
    assert inner.calls[-1] == ("document", ["c", "d"])                    # a from memory; c once
    assert out[0] == out[2] and len(out) == 4
    assert out[1] == (await inner.embed(["a"], "document"))[0]


async def test_the_memory_cache_answers_before_the_database():
    store, inner = FakeStore(), FakeInner()
    embedder = cached(inner, store)
    await embedder.embed(["a"], "query")
    lookups = store.lookups
    await embedder.embed(["a"], "query")
    assert store.lookups == lookups and embedder.stats["memory_hits"] == 1 and len(inner.calls) == 1


async def test_a_query_never_reuses_a_document_vector():
    store, inner = FakeStore(), FakeInner()
    embedder = cached(inner, store)
    doc = await embedder.embed(["creatine"], "document")
    query = await embedder.embed(["creatine"], "query")
    assert len(inner.calls) == 2 and doc != query


async def test_a_broken_database_falls_back_to_the_api_and_never_fails():
    store, inner = FakeStore(broken=True), FakeInner()
    embedder = cached(inner, store)
    out = await embedder.embed(["a", "b"], "document")
    assert len(out) == 2 and len(inner.calls) == 1 and embedder.stats["db_errors"] == 2   # lookup + store


async def test_api_errors_still_reach_the_caller_and_nothing_is_stored():
    store = FakeStore()
    with pytest.raises(ProviderRateLimited):
        await cached(FakeInner(fail=True), store).embed(["a"], "document")
    assert store.rows == {}


def test_the_memory_cache_is_bounded():
    memory = MemoryCache(2)
    for key in "abc":
        memory.put(key, [1.0, 2.0])
    assert len(memory) == 2 and memory.get("a") is None and memory.get("c") == [1.0, 2.0]


async def test_screening_gate_through_the_cache_embeds_each_paper_once_across_runs():
    """The screening gate, unchanged, on two separate services (= two research runs) sharing the database."""
    store, inner = FakeStore(), FakeInner()
    papers = [PaperRecord(source="openalex", title=f"Creatine trial {i}", abstract="Older adults.") for i in range(60)]
    for _ in range(2):
        screener = ScreeningService(LlmGateway([FakeProvider("fake", [])]), embedder=cached(inner, store),
                                    include_at=0.99, exclude_below=-1.0)
        await screener.similarities("creatine and strength", papers)
    assert [len(texts) for _, texts in inner.calls] == [1, 60]           # run 1: brief + 60 papers; run 2: none
