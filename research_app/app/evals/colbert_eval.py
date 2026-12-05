"""
Late interaction (ColBERT) vs today's search (5 Dec 2026): does a vector PER WORD find the fact passage as well as
the cross-encoder reranker, and faster? A benchmark on the ask gold's frozen cases, NO LLM calls and nothing
written to the database.

    python -m app.evals.colbert_eval                                   # answerai-colbert-small-v1
    python -m app.evals.colbert_eval --models answerdotai/answerai-colbert-small-v1 lightonai/LateOn

How the three kinds of model score a passage:

    bge-small     one vector per passage, one per question            score = cosine of the two
    cross-encoder reads question + passage together                   score = the model's output (slow: per pair)
    ColBERT       one vector per TOKEN, passages encoded ahead        score = MaxSim: for every question token, the
                                                                              best-matching passage token, summed

Every variant searches the SAME stored passages of the cases' papers, the same way as chunking_eval: meaning search
only (the keyword half lives in Postgres), introductions x 0.8, at most 3 per paper, k = 8.

    evidence@8    the fact (gold `mentions`) is in a passage of an expected paper among the 8 sent
    fact_mrr      1 / rank of the first such passage (1.0 = always first)
    ms/question   search time per question, question encoding included (passages are encoded ahead)
"""

import argparse
import asyncio
import time
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select

from app.common.logging import setup_logging
from app.config import get_settings
from app.evals.ask_eval import ask_gold, mentioned
from app.evals.cases import db_ids, load_case
from app.repositories.models import PaperChunk
from app.repositories.session import session_scope
from app.services.ask_service import focus
from app.services.retrieval_service import KIND_WEIGHT, PER_PAPER, Hit, diversify

K = 8


@dataclass
class Chunk:
    paper: int
    kind: str
    title: str | None
    text: str


def maxsim(query: np.ndarray, passage: np.ndarray) -> float:
    """ColBERT's late interaction: each question token takes its best passage token; the scores are summed."""
    return float((passage @ query.T).max(axis=0).sum())


def hits_of(chunks: list[Chunk], ids: list[int], scores: list[float]) -> list[Hit]:
    return [Hit(chunk_id=i, paper_id=chunks[i].paper, kind=chunks[i].kind, title=chunks[i].title,
                text=chunks[i].text, score=s) for i, s in zip(ids, scores)]


def finish(hits: list[Hit]) -> list[Hit]:
    """The same last steps for every variant: shift to positive, introductions x 0.8, 3 per paper, k."""
    if hits:
        low = min(h.score for h in hits)
        for h in hits:
            h.score = (h.score - low + 1e-6) * KIND_WEIGHT.get(h.kind, 1.0)
    return diversify(sorted(hits, key=lambda h: -h.score), K, PER_PAPER)


class Colbert:
    def __init__(self, name: str, cache_dir: str):
        from fastembed import LateInteractionTextEmbedding
        self.name = name
        self.model = LateInteractionTextEmbedding(name, cache_dir=cache_dir)

    def passages(self, texts: list[str]) -> list[np.ndarray]:
        # sorted by length so a batch pads little (as LocalEmbedder does), then put back in order
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        out: list[np.ndarray] = [np.empty(0)] * len(texts)
        for i, v in zip(order, self.model.passage_embed([texts[i] for i in order], batch_size=8)):
            out[i] = np.asarray(v, dtype=np.float32)
        return out

    def query(self, text: str) -> np.ndarray:
        return np.asarray(next(iter(self.model.query_embed([text]))), dtype=np.float32)


async def main(model_names: list[str]) -> None:
    from app.dependencies import get_index_service, get_local_embedder
    from app.integrations.embeddings.local import LocalReranker
    s = get_settings()
    embedder = get_local_embedder()
    reranker = LocalReranker(s.rerank_model, cache_dir=s.local_model_dir)
    questions = [q for q in ask_gold() if q.get("mentions")]
    cases = {name: load_case(name) for name in {q["case"] for q in questions}}
    papers_of = {name: {db_ids(c)[p.key]: (i, p.label) for i, p in enumerate(c.papers, start=1)}
                 for name, c in cases.items()}
    all_papers = [pid for ps in papers_of.values() for pid in ps]
    async with session_scope() as session:
        rows = (await session.execute(
            select(PaperChunk.paper_id, PaperChunk.position, PaperChunk.kind, PaperChunk.title, PaperChunk.text,
                   PaperChunk.embedding)
            .where(PaperChunk.paper_id.in_(all_papers), PaperChunk.index_version == get_index_service().version)
            .order_by(PaperChunk.paper_id, PaperChunk.position))).all()
    chunks = [Chunk(r.paper_id, r.kind, r.title, r.text) for r in rows]
    matrix = np.array([list(r.embedding) for r in rows], dtype=np.float32)
    print(f"{len(questions)} questions with facts · {len(chunks)} stored passages of {len(all_papers)} papers · k={K}")

    colberts: dict[str, tuple[Colbert, list[np.ndarray]]] = {}
    for name in model_names:
        started = time.perf_counter()
        model = Colbert(name, s.local_model_dir)
        loaded = time.perf_counter() - started
        started = time.perf_counter()
        vectors = model.passages([c.text for c in chunks])
        took = time.perf_counter() - started
        tokens = sum(len(v) for v in vectors)
        size = sum(v.nbytes for v in vectors) / 1e6
        print(f"  {name}: loaded {loaded:.0f} s · encoded {len(chunks)} passages in {took:.0f} s "
              f"({len(chunks) / took:.1f}/s) · {tokens:,} token vectors x {vectors[0].shape[1]} dims = {size:.0f} MB "
              f"(bge-small: {matrix.nbytes / 1e6:.1f} MB)")
        colberts[name] = (model, vectors)

    # warm the models up so the first question's timing isn't the model load
    await embedder.embed(["warm up"], "query")
    await reranker.scores("warm up", ["warm up"])

    async def bge(q: dict, scope: set[int], top: int) -> list[Hit]:
        qv = np.asarray((await embedder.embed([q["question"]], "query"))[0], dtype=np.float32)
        scores = matrix @ qv
        order = [int(i) for i in np.argsort(-scores) if chunks[i].paper in scope][:top]
        return hits_of(chunks, order, [float(scores[i]) for i in order])

    async def bge_only(q, scope):
        return finish(await bge(q, scope, 30))

    def bge_then_cross(top: int):
        async def run(q, scope):
            hits = await bge(q, scope, top)
            for h, sc in zip(hits, await reranker.scores(q["question"], [h.text for h in hits])):
                h.score = sc
            return finish(hits)
        return run

    def colbert_only(name: str):
        model, vectors = colberts[name]

        async def run(q, scope):
            qv = model.query(q["question"])
            ids = [i for i, c in enumerate(chunks) if c.paper in scope]
            return finish(hits_of(chunks, ids, [maxsim(qv, vectors[i]) for i in ids]))
        return run

    def bge_then_colbert(name: str, top: int):
        model, vectors = colberts[name]

        async def run(q, scope):
            hits = await bge(q, scope, top)
            qv = model.query(q["question"])
            for h in hits:
                h.score = maxsim(qv, vectors[h.chunk_id])
            return finish(hits)
        return run

    variants = {"bge-small (one vector)": bge_only,
                "bge-small -> cross-encoder top 15 (Ask today)": bge_then_cross(15),
                "bge-small -> cross-encoder top 30": bge_then_cross(30)}
    for name in model_names:
        short = name.split("/")[-1]
        variants[f"{short} (ColBERT, all passages)"] = colbert_only(name)
        variants[f"bge-small -> {short} top 30"] = bge_then_colbert(name, 30)

    print("\n| search | evidence@8 | fact_mrr | fact first | ms/question |")
    print("|---|---|---|---|---|")
    misses: dict[str, list[str]] = {}
    for label, run in variants.items():
        found, firsts, ranks, spent = 0, 0, [], 0.0
        misses[label] = []
        for q in questions:
            papers = papers_of[q["case"]]
            ids = db_ids(cases[q["case"]])
            expect = {ids.get(k, k) for k in q["expect"]}
            started = time.perf_counter()
            hits = await run(q, set(focus(q["question"], papers)))
            spent += time.perf_counter() - started
            rank = next((n for n, h in enumerate(hits, 1) if h.paper_id in expect and mentioned(h.text, q["mentions"])),
                        None)
            found += rank is not None
            firsts += rank == 1
            ranks.append(rank)
            if rank is None:
                misses[label].append(q["question"][:80])
        n = len(questions)
        print(f"| {label} | {found / n:.3f} | {sum(1 / r for r in ranks if r) / n:.3f} | {firsts}/{n} | "
              f"{spent / n * 1000:.0f} |")
    print()
    for label, missed in misses.items():
        for m in missed:
            print(f"  [{label}] not sent: {m}")


if __name__ == "__main__":
    setup_logging("WARNING")
    parser = argparse.ArgumentParser(prog="app.evals.colbert_eval")
    parser.add_argument("--models", nargs="+", default=["answerdotai/answerai-colbert-small-v1"],
                        help="FastEmbed late-interaction models (downloaded into local_model_dir on first use)")
    args = parser.parse_args()
    asyncio.run(main(args.models))
