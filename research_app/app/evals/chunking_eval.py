"""
Fixed vs semantic chunking (4 Dec 2026): does cutting where the topic changes put the fact in a passage the search
finds? A benchmark on the ask gold's frozen cases, NO LLM calls and nothing written to the database.

    python -m app.evals.chunking_eval                    # fixed (stored) vs semantic at a few cut shares
    python -m app.evals.chunking_eval --rerank           # the same, with the cross-encoder re-ordering the 30 best

The cases' sections are rebuilt from the stored passages (neighbours of one section joined, the 1-sentence overlap
removed), then cut again by chunking.semantic_split and embedded with the local model, all in memory. Both variants
are searched the SAME way: meaning search only (the keyword half lives in Postgres, over the stored passages, so it
can't search in-memory chunks), top 30, optional rerank, introductions x 0.8, at most 3 per paper, k = 8.

    evidence@8    the fact (gold `mentions`) is in a passage of an expected paper among the 8 sent
    fact_mrr      1 / rank of the first such passage (1.0 = always first)
    chars         characters sent per question (bigger passages cost more tokens)
    passages      how many passages the cases' papers became, and their mean size
"""

import argparse
import asyncio
from collections import defaultdict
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
from app.services.chunking import semantic_split, sentences
from app.services.retrieval_service import KIND_WEIGHT, PER_PAPER, Hit, diversify, join_overlapping

K, CANDIDATES = 8, 30


@dataclass
class Chunk:
    paper: int
    kind: str
    title: str | None
    text: str


def sections_from(rows) -> list[tuple[int, str, str | None, str]]:
    """Stored passages (in position order per paper) -> (paper, kind, title, section text)."""
    out: list[list] = []
    for r in rows:
        if out and out[-1][0] == r.paper_id and out[-1][1] == r.kind and out[-1][2] == r.title:
            out[-1][3] = join_overlapping(out[-1][3], r.text)
        else:
            out.append([r.paper_id, r.kind, r.title, r.text])
    return [tuple(s) for s in out]


async def search(question_vector, chunks: list[Chunk], matrix: np.ndarray, scope: set[int], question: str,
                 reranker) -> list[Hit]:
    scores = matrix @ np.asarray(question_vector, dtype=np.float32)
    order = [i for i in np.argsort(-scores) if chunks[i].paper in scope][:CANDIDATES]
    hits = [Hit(chunk_id=int(i), paper_id=chunks[i].paper, kind=chunks[i].kind, title=chunks[i].title,
                text=chunks[i].text, score=float(scores[i])) for i in order]
    if reranker is not None and hits:
        raw = await reranker.scores(question, [h.text for h in hits])
        low = min(raw)
        for h, s in zip(hits, raw):
            h.score = s - low + 1e-6
    for h in hits:
        h.score *= KIND_WEIGHT.get(h.kind, 1.0)
    return diversify(sorted(hits, key=lambda h: -h.score), K, PER_PAPER)


async def main(shares: list[float], rerank: bool) -> None:
    from app.dependencies import get_index_service, get_local_embedder
    from app.integrations.embeddings.local import LocalReranker
    s = get_settings()
    embedder = get_local_embedder()
    reranker = LocalReranker(s.rerank_model, cache_dir=s.local_model_dir) if rerank else None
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
    fixed = [Chunk(r.paper_id, r.kind, r.title, r.text) for r in rows]
    variants = {"fixed (stored)": (fixed, np.array([list(r.embedding) for r in rows], dtype=np.float32))}

    sections = sections_from(rows)
    split = [sentences(text) for _, _, _, text in sections]
    flat = [x for parts in split for x in parts]
    print(f"{len(rows)} stored passages · {len(sections)} sections · {len(flat)} sentences: embedding them...")
    vectors = await embedder.embed(flat, "document")
    for share in shares:
        chunks, at = [], 0
        for (paper, kind, title, _), parts in zip(sections, split):
            for text in semantic_split(parts, vectors[at:at + len(parts)], cut_share=share):
                chunks.append(Chunk(paper, kind, title, text))
            at += len(parts)
        matrix = np.array(await embedder.embed([c.text for c in chunks], "document"), dtype=np.float32)
        variants[f"semantic {share:.0%}"] = (chunks, matrix)

    qvectors = await embedder.embed([q["question"] for q in questions], "query")
    print(f"\n{len(questions)} questions with facts · meaning search{' + rerank' if rerank else ''} · k={K}\n")
    print("| chunks | passages | mean chars | evidence@8 | fact_mrr | chars sent |")
    print("|---|---|---|---|---|---|")
    for name, (chunks, matrix) in variants.items():
        found, ranks, sent = 0, [], 0
        misses = defaultdict(list)
        for q, qv in zip(questions, qvectors):
            papers = papers_of[q["case"]]
            ids = db_ids(cases[q["case"]])
            expect = {ids.get(k, k) for k in q["expect"]}
            hits = await search(qv, chunks, matrix, set(focus(q["question"], papers)), q["question"], reranker)
            sent += sum(len(h.text) for h in hits)
            rank = next((n for n, h in enumerate(hits, 1) if h.paper_id in expect and mentioned(h.text, q["mentions"])),
                        None)
            found += rank is not None
            ranks.append(rank)
            if rank is None:
                misses[name].append(q["question"][:70])
        n = len(questions)
        mean = sum(len(c.text) for c in chunks) / len(chunks)
        print(f"| {name} | {len(chunks)} | {mean:.0f} | {found / n:.3f} | "
              f"{sum(1 / r for r in ranks if r) / n:.3f} | {sent / n:.0f} |")
        for m in misses[name]:
            print(f"    not sent: {m}")


if __name__ == "__main__":
    setup_logging("WARNING")
    parser = argparse.ArgumentParser(prog="app.evals.chunking_eval")
    parser.add_argument("--shares", nargs="+", type=float, default=[0.1, 0.2, 0.3],
                        help="semantic_split cut shares: the lowest-similarity share of sentence pairs that may cut")
    parser.add_argument("--rerank", action="store_true", help="re-order the 30 best with the cross-encoder")
    args = parser.parse_args()
    asyncio.run(main(args.shares, args.rerank))
