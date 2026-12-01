"""Local embeddings + reranking (FastEmbed): order kept despite length-sorted batches, query vs passage, unit
vectors, one model per process, reranking in the search, and the wiring by settings. Fake models: no ONNX."""

import asyncio
import math
from types import SimpleNamespace

import pytest

from app import dependencies as deps
from app.integrations.embeddings.local import LocalEmbedder, LocalReranker
from app.services import retrieval_service as rs
from app.services.retrieval_service import Hit


class FakeTextEmbedding:
    """Like fastembed.TextEmbedding: the vector says which call made it and the text's length."""

    def __init__(self, dims=4):
        self.dims, self.batches = dims, []

    def _embed(self, texts, tag, batch_size):
        texts = list(texts)
        self.batches += [len(texts[i:i + batch_size]) for i in range(0, len(texts), batch_size)]
        for t in texts:
            yield [tag, float(len(t)), 3.0, 4.0][:self.dims]

    def passage_embed(self, texts, batch_size=8):
        return self._embed(texts, 1.0, batch_size)

    def query_embed(self, texts, batch_size=8):
        return self._embed(texts, 2.0, batch_size)


async def test_vectors_come_back_in_the_callers_order_even_though_batches_are_length_sorted():
    model = FakeTextEmbedding()
    loads = []
    embedder = LocalEmbedder("fake/model", 4, batch=2, factory=lambda: loads.append(1) or model)
    texts = ["a much longer passage here", "short", "middle text"]
    vectors = await embedder.embed(texts, "document")
    assert [round(v[1] / v[0]) for v in vectors] == [len(t) for t in texts]     # each text got its own vector
    assert all(math.isclose(math.hypot(*v), 1.0) for v in vectors)          # unit length
    assert model.batches == [2, 1]
    await embedder.embed(["what dose?"], "query")
    assert loads == [1]                                                     # the model loaded once
    assert embedder.name == "fake/model:4"


async def test_questions_and_passages_are_embedded_differently():
    embedder = LocalEmbedder("fake/model", 4, factory=FakeTextEmbedding)
    [q] = await embedder.embed(["dose"], "query")
    [d] = await embedder.embed(["dose"], "document")
    assert q != d                                       # query_embed vs passage_embed (BGE's query instruction)


async def test_a_model_with_the_wrong_size_is_refused():
    embedder = LocalEmbedder("fake/model", 384, factory=FakeTextEmbedding)
    with pytest.raises(RuntimeError, match="returned 4 dimensions, expected 384"):
        await embedder.embed(["x"], "document")


async def test_a_model_that_cannot_load_looks_like_an_unavailable_embedding_service():
    from app.domain.errors import ProviderUnavailable

    def missing():
        raise FileNotFoundError("data/models/BAAI--bge-small: no such file")
    embedder = LocalEmbedder("BAAI/bge-small-en-v1.5", 384, factory=missing)
    with pytest.raises(ProviderUnavailable, match="FileNotFoundError"):     # the gate/ranking/search fall back
        await embedder.embed(["x"], "document")


async def test_one_shared_model_works_from_two_event_loops_and_runs_one_batch_at_a_time():
    running, overlap = [0], [False]

    class Slow(FakeTextEmbedding):
        def _embed(self, texts, tag, batch_size):
            running[0] += 1
            overlap[0] |= running[0] > 1
            import time
            time.sleep(0.05)
            running[0] -= 1
            return super()._embed(texts, tag, batch_size)
    embedder = LocalEmbedder("fake/model", 4, factory=Slow)

    async def both():
        await asyncio.gather(embedder.embed(["a"], "document"), embedder.embed(["b"], "document"))
    await both()
    await asyncio.get_running_loop().run_in_executor(None, lambda: asyncio.run(both()))   # another event loop
    assert overlap[0] is False


async def test_the_reranker_scores_each_passage_with_the_question():
    class FakeCrossEncoder:
        def rerank(self, query, documents, batch_size=8):
            return [float(query in d) * 10 - len(d) / 100 for d in documents]
    reranker = LocalReranker("fake/reranker", factory=FakeCrossEncoder)
    scores = await reranker.scores("creatine", ["creatine dose 5 g", "triceps force", "creatine"])
    assert scores[2] > scores[0] > scores[1]
    assert await reranker.scores("x", []) == []


# ---------- reranking inside the search ----------

def hit(cid, kind="results", score=0.5, text="t"):
    return Hit(chunk_id=cid, paper_id=cid, kind=kind, title=None, text=text, score=score)


class ScoreByText:
    def __init__(self, fail=False):
        self.fail = fail

    async def scores(self, question, passages):
        if self.fail:
            raise RuntimeError("model file missing")
        return [float(p.count("dose")) for p in passages]


async def test_reranking_reorders_the_best_passages_and_introductions_still_count_less():
    service = rs.RetrievalService(None, None, reranker=ScoreByText(), rerank_candidates=3)
    hits = [hit(1, score=0.9, text="no answer here"), hit(2, kind="introduction", text="dose dose"),
            hit(3, text="dose dose"), hit(4, score=0.1, text="dose dose dose (beyond the candidates)")]
    ordered = await service._rerank("what dose?", hits)
    assert [h.chunk_id for h in ordered] == [3, 2, 1, 4]       # 3 beats 2 (introduction x 0.8); 4 stays below


async def test_a_failing_reranker_keeps_the_fused_order():
    service = rs.RetrievalService(None, None, reranker=ScoreByText(fail=True))
    hits = [hit(1, score=0.9), hit(2, score=0.5)]
    assert await service._rerank("q", hits) == hits


# ---------- wiring by settings ----------

def settings(**over):
    base = dict(embedding_provider="local", screening_embedding_provider=None, local_embedding_model="BAAI/bge-small-en-v1.5",
                local_embedding_dimensions=384, local_model_dir="data/models", local_model_threads=None,
                gemini_api_key=None, screen_include_at=0.75, screen_exclude_below=0.62, screen_borderline_sim=0.70,
                local_screen_include_at=0.80, local_screen_exclude_below=0.55, local_screen_borderline_sim=0.68,
                rerank_enabled=True, rerank_model="Xenova/ms-marco-MiniLM-L-6-v2", rerank_candidates=30)
    return SimpleNamespace(**(base | over))


def test_the_gate_uses_the_thresholds_of_the_model_in_use():
    assert deps.gate_thresholds(settings()) == (0.80, 0.55, 0.68)
    assert deps.gate_thresholds(settings(embedding_provider="gemini")) == (0.75, 0.62, 0.70)
    assert deps.embeddings_available(settings()) is True                       # local needs no key
    assert deps.embeddings_available(settings(embedding_provider="gemini")) is False
    assert deps.embeddings_available(settings(embedding_provider="gemini", gemini_api_key="k")) is True


def test_screening_can_use_the_local_model_while_questions_keep_gemini():
    split = settings(embedding_provider="gemini", screening_embedding_provider="local", gemini_api_key="k")
    assert deps.screening_provider(split) == "local"
    assert deps.gate_thresholds(split) == (0.80, 0.55, 0.68)                   # the LOCAL model's scale
    assert deps.embeddings_available(split, "local") is True
    assert deps.screening_provider(settings(embedding_provider="gemini")) == "gemini"   # None = the same


def test_local_provider_gives_one_shared_embedder_and_a_reranker(monkeypatch):
    monkeypatch.setattr(deps, "get_settings", lambda: settings())
    deps.get_local_embedder.cache_clear()
    deps.get_reranker.cache_clear()
    try:
        first, second = deps.get_api_embedder(), deps.get_api_embedder()
        assert first is second and first.name == "BAAI/bge-small-en-v1.5:384"
        assert deps.get_reranker().model == "Xenova/ms-marco-MiniLM-L-6-v2"
        monkeypatch.setattr(deps, "get_settings", lambda: settings(rerank_enabled=False))
        deps.get_reranker.cache_clear()
        assert deps.get_reranker() is None
    finally:
        deps.get_local_embedder.cache_clear()
        deps.get_reranker.cache_clear()
