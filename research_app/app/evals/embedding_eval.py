"""
Which embedding model (and is the reranker worth it)? A benchmark on Tracer's own passages, with NO LLM calls and
nothing written to the database (1 Dec 2026).

    python -m app.evals.embedding_eval                       # gemini (stored vectors) vs bge-small vs bge-base
    python -m app.evals.embedding_eval --models bge-small    # one local model only (no Gemini API calls)

Every model embeds the SAME passages (the indexed ones in paper_chunks: same chunker, same text) in memory; the
keyword half of the search comes from Postgres exactly as in production, and both are merged with the
production fusion (fuse, KIND_WEIGHT, diversify). So the only thing that changes between rows is the model.

    gold      evals/gold/ask.yaml (answerable questions) + ask_multipart.yaml (each part): the case paper(s) that
              hold the answer, searched over that case's papers, like the ask suite
                recall@8      an expected paper among the 8 passages the answer would get (production k)
                mrr           1 / position of the first passage from an expected paper (1.0 = always first)
                meaning_mrr   the same for the MEANING search alone: the purest measure of the model
    titles    each indexed paper's title as the question, searched over ALL indexed passages (~3,700), meaning
              search alone: does the model put that paper's own passages first? Bigger (112 queries), easier
                hit@1, hit@5, mrr
    speed     passages embedded per second on this machine, and the process's peak memory
    +rerank   the gold rows again with the cross-encoder re-ordering the 30 fused candidates
    gate      the screening gate's thresholds for this model, by the rule that set Gemini's (config.py): on the
              labelled papers (evals/gold/screening.yaml), include from just above the best-scoring "not relevant"
              paper, exclude just below the worst-scoring "relevant" one; plus how many papers that would decide
              without an LLM call. Similarities are on each model's own scale: thresholds never carry over.
"""

import argparse
import asyncio
import json
import resource
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import func, select

from app.evals.cases import db_ids, load_case
from app.evals.labels import GOLD_DIR, read_yaml
from app.evals.scorecard import RESULTS_DIR
from app.repositories.models import Paper, PaperChunk
from app.repositories.session import session_scope
from app.services.ask_service import focus
from app.services.chunking import with_header
from app.services.retrieval_service import CANDIDATES, KIND_WEIGHT, PER_PAPER, Hit, diversify, fuse, or_query

K = 8                                     # passages an answer gets (AskService)
MODELS = {"bge-small": ("BAAI/bge-small-en-v1.5", 384), "bge-base": ("BAAI/bge-base-en-v1.5", 768)}


@dataclass
class Target:
    case: str
    question: str
    expect: set[int]                      # database paper ids; any of them counts
    scope: list[int]                      # the papers searched (the case's, or the ones the question names)


@dataclass
class Passages:
    ids: list[int]
    paper: dict[int, int]
    kind: dict[int, str]
    text: dict[int, str]
    section: dict[int, str | None] = field(default_factory=dict)
    gemini: dict[int, list[float]] = field(default_factory=dict)


class Matrix:
    """All passage vectors of one model as one NumPy matrix: one matrix product scores every passage."""

    def __init__(self, vectors: dict[int, list[float]]):
        self.ids = np.array(list(vectors))
        self.m = np.array(list(vectors.values()), dtype=np.float32)


def ranked(query: list[float], vectors: Matrix, within: set[int] | None = None) -> list[int]:
    """Passage ids by cosine similarity (vectors are unit length, so a dot product), best first."""
    scores = vectors.m @ np.asarray(query, dtype=np.float32)
    order = vectors.ids[np.argsort(-scores)]
    return [int(i) for i in order if within is None or int(i) in within]


def first_rank(order: list[int], good: set[int], paper: dict[int, int]) -> int | None:
    return next((n for n, cid in enumerate(order, start=1) if paper[cid] in good), None)


def mrr(ranks: list[int | None]) -> float:
    return sum(1 / r for r in ranks if r) / len(ranks) if ranks else 0.0


async def load_passages() -> Passages:
    async with session_scope() as session:
        rows = (await session.execute(select(PaperChunk.id, PaperChunk.paper_id, PaperChunk.kind, PaperChunk.text,
                                             PaperChunk.embedding, PaperChunk.title))).all()
    p = Passages(ids=[r[0] for r in rows], paper={}, kind={}, text={})
    for cid, pid, kind, text_, vector, section in rows:
        p.paper[cid], p.kind[cid], p.text[cid], p.section[cid] = pid, kind, text_, section
        p.gemini[cid] = [float(x) for x in vector]
    return p


def gold_targets() -> list[Target]:
    targets, cases = [], {}
    questions = (read_yaml(GOLD_DIR / "ask.yaml") or {}).get("questions", [])
    multi = (read_yaml(GOLD_DIR / "ask_multipart.yaml") or {}).get("questions", [])
    for q in questions + multi:
        case = cases.setdefault(q["case"], load_case(q["case"]))
        ids = db_ids(case)
        papers = {ids[p.key]: (i, p.label) for i, p in enumerate(case.papers, start=1)}
        scope = focus(q["question"], papers)
        groups = [q.get("expect") or []] if "parts" not in q else q["parts"]
        if "parts" not in q and not q.get("answerable", True):
            continue
        for part in groups:
            if part:
                targets.append(Target(q["case"], q["question"], {ids.get(k, k) for k in part}, scope))
    return targets


async def keyword_ranking(question: str, scope: list[int]) -> list[int]:
    """The keyword half of the production search (Postgres full text, OR of the question's words)."""
    query = or_query(question)
    if not query:
        return []
    tsq = func.to_tsquery("english", query)
    async with session_scope() as session:
        return list(await session.scalars(
            select(PaperChunk.id).where(PaperChunk.paper_id.in_(scope), PaperChunk.tsv.op("@@")(tsq))
            .order_by(func.ts_rank_cd(PaperChunk.tsv, tsq).desc()).limit(CANDIDATES)))


def final_hits(fused: list[tuple[int, float]], p: Passages) -> list[Hit]:
    hits = [Hit(chunk_id=cid, paper_id=p.paper[cid], kind=p.kind[cid], title=None, text=p.text[cid],
                score=score * KIND_WEIGHT.get(p.kind[cid], 1.0)) for cid, score in fused]
    return diversify(sorted(hits, key=lambda h: -h.score), K, PER_PAPER)


async def gold_scores(targets: list[Target], queries: list[list[float]], vectors: Matrix,
                      p: Passages, keywords: list[list[int]], reranker=None) -> dict[str, float]:
    found, ranks, meaning_ranks = 0, [], []
    for t, qv, kw in zip(targets, queries, keywords):
        meaning = ranked(qv, vectors, {c for c in p.ids if p.paper[c] in set(t.scope)})[:CANDIDATES]
        meaning_ranks.append(first_rank(meaning, t.expect, p.paper))
        fused = fuse(meaning, kw)[:CANDIDATES]
        if reranker is not None:
            scores = await reranker.scores(t.question, [p.text[c] for c, _ in fused])
            fused = sorted(((c, s) for (c, _), s in zip(fused, scores)), key=lambda x: -x[1])
            low = min((s for _, s in fused), default=0.0)
            fused = [(c, s - low + 1e-6) for c, s in fused]          # positive, so KIND_WEIGHT still lowers
        hits = final_hits(fused, p)
        found += any(h.paper_id in t.expect for h in hits)
        ranks.append(first_rank([h.chunk_id for h in hits], t.expect, p.paper))
    n = len(targets)
    return {"recall@8": found / n, "mrr": mrr(ranks), "meaning_mrr": mrr(meaning_ranks)}


def title_scores(titles: dict[int, str], queries: list[list[float]], vectors: Matrix,
                 p: Passages) -> dict[str, float]:
    ranks = []
    for (pid, _), qv in zip(titles.items(), queries):
        ranks.append(first_rank(ranked(qv, vectors), {pid}, p.paper))
    n = len(ranks)
    return {"hit@1": sum(r == 1 for r in ranks) / n, "hit@5": sum(bool(r) and r <= 5 for r in ranks) / n,
            "mrr": mrr(ranks)}


class Patient:
    """The Gemini embedder, but a benchmark may wait: on "quota used up, wait N s" it waits and goes on, in small
    pieces (the app itself gives up after 60 s instead: a user is waiting there)."""

    def __init__(self, inner, piece: int = 20, tries: int = 12):
        self.inner, self.piece, self.tries = inner, piece, tries

    async def embed(self, texts: list[str], task: str) -> list[list[float]]:
        from app.domain.errors import ProviderRateLimited
        out: list[list[float]] = []
        for start in range(0, len(texts), self.piece):
            for attempt in range(self.tries):
                try:
                    out += await self.inner.embed(texts[start:start + self.piece], task)
                    break
                except ProviderRateLimited as e:
                    wait = (e.retry_after or 60) + 2
                    print(f"  gemini quota: waiting {wait:.0f}s ({start}/{len(texts)} {task} texts done)")
                    await asyncio.sleep(wait)
            else:
                raise RuntimeError("the Gemini embedding quota did not come back")
        return out


INCLUDE_MARGIN, EXCLUDE_MARGIN = 0.03, 0.02     # Gemini: 0.715 -> 0.75 and 0.644 -> 0.62


async def gate_calibration(embedder, abstract_chars: int = 500) -> dict:
    """Similarity of each labelled paper (title + abstract, as ScreeningService.embed_text) to its case brief."""
    from app.evals.cases import list_cases
    from app.evals.labels import load_screening_gold
    gold = load_screening_gold()
    sims: list[tuple[str, float]] = []
    for name in list_cases():
        if name not in gold:
            continue
        case = load_case(name)
        candidates = [c for c in case.candidates if c.key in gold[name]]
        brief = (await embedder.embed([case.brief], "query"))[0]
        texts = [f"{c.paper.title}\n{(c.paper.abstract or '').strip()[:abstract_chars]}" for c in candidates]
        for c, v in zip(candidates, await embedder.embed(texts, "document")):
            sims.append((gold[name][c.key]["gold"], float(np.dot(brief, v))))
    relevant = [x for g, x in sims if g == "relevant"]
    not_relevant = [x for g, x in sims if g == "not relevant"]
    include = round(max(not_relevant) + INCLUDE_MARGIN, 3)
    exclude = round(min(relevant) - EXCLUDE_MARGIN, 3)
    return {"labelled": len(sims), "min_relevant": round(min(relevant), 3),
            "max_not_relevant": round(max(not_relevant), 3), "include_at": include, "exclude_below": exclude,
            "borderline_sim": round((include + exclude) / 2, 3),
            "decided_without_llm": round(sum(x >= include or x < exclude for _, x in sims) / len(sims), 3)}


def peak_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


async def main(models: list[str], rerank_models: list[str]) -> None:
    from app.config import get_settings
    from app.integrations.embeddings.local import LocalEmbedder, LocalReranker
    settings = get_settings()
    p = await load_passages()
    async with session_scope() as session:
        titles = dict((await session.execute(
            select(Paper.id, Paper.title).where(Paper.id.in_(set(p.paper.values()))))).all())
    targets = gold_targets()
    keywords = [await keyword_ranking(t.question, t.scope) for t in targets]
    print(f"{len(p.ids)} passages of {len(titles)} papers · {len(targets)} gold targets · {len(titles)} title queries")
    rerankers = {m: LocalReranker(m, cache_dir=settings.local_model_dir) for m in rerank_models}
    rows: dict[str, dict] = {}

    for name in models:
        row: dict = {}
        if name == "gemini":
            from app.dependencies import close_resources, get_embedder
            embedder = Patient(get_embedder())              # cached: questions embedded before cost nothing
            started = time.perf_counter()
            gold_q = await embedder.embed([t.question for t in targets], "query")
            title_q = await embedder.embed(list(titles.values()), "query")
            row["query_seconds"] = round(time.perf_counter() - started, 1)
            vectors = Matrix(p.gemini)
            await close_resources()
        else:
            base, headers = name.removesuffix("+headers"), name.endswith("+headers")
            model, dims = MODELS[base]
            embedder = LocalEmbedder(model, dims, cache_dir=settings.local_model_dir)
            await embedder.embed(["warm up"], "document")   # load the model before the clock starts
            started = time.perf_counter()
            texts = [with_header(titles.get(p.paper[c]), p.kind[c], p.section.get(c), p.text[c]) if headers
                     else p.text[c] for c in p.ids]
            docs = await embedder.embed(texts, "document")
            seconds = time.perf_counter() - started
            row["passages_per_s"] = round(len(p.ids) / seconds, 1)
            row["embed_all_seconds"] = round(seconds, 1)
            vectors = Matrix(dict(zip(p.ids, docs)))
            gold_q = await embedder.embed([t.question for t in targets], "query")
            title_q = await embedder.embed(list(titles.values()), "query")
        row["gold"] = await gold_scores(targets, gold_q, vectors, p, keywords)
        row["titles"] = title_scores(titles, title_q, vectors, p)
        row["gate"] = await gate_calibration(embedder)
        for m, reranker in rerankers.items():
            started = time.perf_counter()
            key = "gold+rerank" if m == rerank_models[0] else f"gold+rerank {m}"
            row[key] = await gold_scores(targets, gold_q, vectors, p, keywords, reranker)
            row[key]["seconds"] = round(time.perf_counter() - started, 1)
        row["peak_memory_mb"] = round(peak_mb())
        rows[name] = row
        print(name, json.dumps(row))

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"{stamp}-embeddings.json").write_text(json.dumps(rows, indent=2))
    md = [f"# Embedding benchmark · {stamp}", "",
          f"{len(p.ids)} passages · {len(titles)} papers · {len(targets)} gold targets (ask + multipart parts)", "",
          "| model | gold recall@8 | gold mrr | gold meaning mrr | +rerank recall@8 | +rerank mrr | "
          "titles hit@1 | titles hit@5 | titles mrr | passages/s | peak MB |", "|---|" + "---|" * 10]
    for name, r in rows.items():
        g, t, gr = r["gold"], r["titles"], r.get("gold+rerank", {})
        md.append(f"| {name} | {g['recall@8']:.3f} | {g['mrr']:.3f} | {g['meaning_mrr']:.3f} | "
                  f"{gr.get('recall@8', float('nan')):.3f} | {gr.get('mrr', float('nan')):.3f} | {t['hit@1']:.3f} | "
                  f"{t['hit@5']:.3f} | {t['mrr']:.3f} | {r.get('passages_per_s', '-')} | {r['peak_memory_mb']} |")
    md += ["", "| model | labelled | min relevant | max not relevant | include_at | exclude_below | borderline | "
           "decided without LLM |", "|---|" + "---|" * 7]
    for name, r in rows.items():
        g = r["gate"]
        md.append(f"| {name} | {g['labelled']} | {g['min_relevant']} | {g['max_not_relevant']} | {g['include_at']} | "
                  f"{g['exclude_below']} | {g['borderline_sim']} | {g['decided_without_llm']:.0%} |")
    (RESULTS_DIR / f"{stamp}-embeddings.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="app.evals.embedding_eval")
    parser.add_argument("--models", nargs="+", default=["gemini", "bge-small", "bge-base"],
                        choices=["gemini", *MODELS, *(f"{m}+headers" for m in MODELS)])
    parser.add_argument("--no-rerank", action="store_true")
    parser.add_argument("--rerank-models", nargs="+", default=None,
                        help="cross-encoders to compare (default: RERANK_MODEL); extra ones are printed as JSON")
    args = parser.parse_args()
    from app.config import get_settings
    chosen = [] if args.no_rerank else (args.rerank_models or [get_settings().rerank_model])
    asyncio.run(main(args.models, chosen))
