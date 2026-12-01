"""
Local embeddings and reranking (1 Dec 2026): small models that run on this machine's CPU with FastEmbed (ONNX
Runtime, no PyTorch). No API key, no quota, no network after the first download.

Why: the job timeline of a real research run (job 2582) spent 69% of its time waiting for Gemini's free
embedding quota (90 texts a minute). A local model embeds a topic's passages in seconds.

    LocalEmbedder   text -> vector, behind the same Embedder interface as GeminiEmbedder (gemini.py), so the
                    index, the screening gate and the search don't care which one runs. Questions and passages
                    are embedded differently on purpose (query_embed / passage_embed: BGE adds an instruction to
                    a query), like Gemini's RETRIEVAL_QUERY / RETRIEVAL_DOCUMENT task types.
    LocalReranker   a cross-encoder: reads the question and ONE passage together and scores how well the passage
                    answers it. Much better at "does this answer it?" than comparing two separate vectors, but
                    slower (one model run per passage), so it only re-orders the ~30 best passages of a search.

The models are downloaded once into LOCAL_MODEL_DIR (`python -m app.cli models fetch`), then used offline.
Inference is CPU-heavy and not async, so it runs in a worker thread (asyncio.to_thread) and one batch at a time
per model (a lock): ONNX Runtime already uses all cores for one batch, two at once would only fight.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.common.logging import get_logger
from app.common.tracing import annotate, span
from app.domain.errors import ProviderUnavailable
from app.integrations.embeddings.gemini import Task, normalise

log = get_logger(__name__)

BATCH = 8   # texts per model run. Measured 1 Dec 2026 (bge-small, 200 passages, length-sorted): 8 -> 11.6/s 627 MB;
            # 16 -> 9.3/s 735 MB; unsorted 32 -> 6.1/s 1.4 GB (a batch is padded to its longest text)


def _fastembed():
    """FastEmbed, imported only when a local model is actually used (it loads ONNX Runtime)."""
    import fastembed
    import fastembed.rerank.cross_encoder  # noqa: F401 (makes fastembed.rerank.cross_encoder reachable)
    return fastembed


class _Loaded:
    """A model loaded once, on first use, from the local model folder; then shared by every call. `run` holds a
    thread lock while the model works: one batch at a time (ONNX Runtime already uses every core for one), and a
    thread lock (not an asyncio one) works from any event loop."""

    def __init__(self, factory: Callable[[], object]):
        self.factory, self.model, self._load, self._run = factory, None, threading.Lock(), threading.Lock()

    def get(self):
        with self._load:
            if self.model is None:
                started = time.perf_counter()
                self.model = self.factory()
                log.info("local model loaded in %.1fs", time.perf_counter() - started)
            return self.model

    def run(self, work: Callable[[object], object]):
        model = self.get()
        with self._run:
            return work(model)


class LocalEmbedder:
    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", dimensions: int = 384,
                 cache_dir: str | Path | None = None, threads: int | None = None, batch: int = BATCH,
                 factory: Callable[[], object] | None = None):
        self.model, self.dimensions, self.batch = model, dimensions, batch
        self.name = f"{model}:{dimensions}"          # stored with every vector (index_version, embedding cache)
        self._model = _Loaded(factory or (lambda: _fastembed().TextEmbedding(
            model, cache_dir=str(cache_dir) if cache_dir else None, threads=threads)))

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]:
        if not texts:
            return []
        with span(f"embed {len(texts)} texts (local)", kind="embed", texts=len(texts), task=task, model=self.model):
            try:
                vectors = await asyncio.to_thread(self._model.run, lambda model: self._run(model, texts, task))
            except Exception as e:      # model files missing, no network for the first download, ONNX error ...
                # -> the same error as an embedding API that is down: the gate, the ranking and the search all
                # fall back without it (keywords, the LLM) instead of failing a research run
                raise ProviderUnavailable("local-embed", f"{self.model}: {type(e).__name__}: {e}"[:300]) from e
        if vectors and len(vectors[0]) != self.dimensions:
            raise RuntimeError(f"{self.model} returned {len(vectors[0])} dimensions, expected {self.dimensions}")
        return vectors

    def _run(self, model, texts: list[str], task: Task) -> list[list[float]]:
        run = model.query_embed if task == "query" else model.passage_embed
        # a batch is padded to its LONGEST text: sorted by length, each batch holds similar lengths and wastes
        # little work on padding (then put back in the caller's order)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        vectors = [normalise([float(x) for x in v]) for v in run([texts[i] for i in order], batch_size=self.batch)]
        out: list[list[float]] = [[] for _ in texts]
        for i, v in zip(order, vectors):
            out[i] = v
        return out


class LocalReranker:
    """Scores (question, passage) pairs with a cross-encoder: higher = answers the question better."""

    def __init__(self, model: str = "Xenova/ms-marco-MiniLM-L-6-v2", cache_dir: str | Path | None = None,
                 threads: int | None = None, factory: Callable[[], object] | None = None):
        self.model = model
        self._model = _Loaded(factory or (lambda: _fastembed().rerank.cross_encoder.TextCrossEncoder(
            model, cache_dir=str(cache_dir) if cache_dir else None, threads=threads)))

    async def scores(self, question: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        with span(f"rerank {len(passages)} passages", kind="embed", passages=len(passages), model=self.model):
            scores = await asyncio.to_thread(self._model.run, lambda model: [
                float(s) for s in model.rerank(question, passages, batch_size=BATCH)])
            annotate(best=round(max(scores), 2))
        return scores


def fetch(models: list[tuple[str, str]], cache_dir: str | Path) -> None:
    """Download models into cache_dir (needs the network once). models: [("embed" | "rerank", name)]."""
    fe = _fastembed()
    for kind, name in models:
        started = time.perf_counter()
        if kind == "embed":
            fe.TextEmbedding(name, cache_dir=str(cache_dir))
        else:
            fe.rerank.cross_encoder.TextCrossEncoder(name, cache_dir=str(cache_dir))
        print(f"  {kind:6} {name}: ready ({time.perf_counter() - started:.0f}s)")
