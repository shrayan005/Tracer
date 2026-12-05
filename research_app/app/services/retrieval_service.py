"""
Finding passages (step 7.6b): meaning search + keyword search, merged.

    meaning   the question's embedding vs every passage's (pgvector cosine distance): finds "1-RM" for "strength"
    keywords  Postgres full text, ANY of the question's words (OR), ranked: finds exact terms like "HMB", "0.3 g"
    merged    reciprocal rank fusion: score = sum of 1 / (60 + rank) over both lists, so a passage that is
              good in EITHER list rises, and one good in both rises most. No weights to tune.

Only the papers the caller may see are searched (a topic's selected papers, or all of a user's).
"""

import asyncio
import math
import re
from dataclasses import dataclass, replace

from sqlalchemy import func, select, text

from app.common.logging import get_logger
from app.common.timing import Timings
from app.domain.errors import ProviderError
from app.integrations.embeddings.gemini import Embedder
from app.repositories.models import PaperChunk
from app.repositories.session import UnitOfWork
from app.services.chunking import sentences
from app.services.prefilter import keywords

log = get_logger(__name__)
CANDIDATES = 30                  # from each search, before merging
EMBED_TIMEOUT = 90.0             # a question never waits longer than this for its embedding
RRF_K = 60                       # the usual constant: dampens the gap between rank 1 and rank 2
HIGHLIGHT = ("\u0002", "\u0003")  # markers around matched words in snippets (never in paper text)
# measured (7.6b probe): one paper filled every slot ("what dose did the TRIALS use?" -> only 2 reviews),
# and Introduction passages describe OTHER studies. So: at most 3 passages per paper, introductions ranked lower.
PER_PAPER = 3
KIND_WEIGHT = {"introduction": 0.8}


@dataclass
class Hit:
    chunk_id: int
    paper_id: int
    kind: str
    title: str | None
    text: str
    score: float
    meaning_rank: int | None = None   # 1 = best; None = not in that list
    keyword_rank: int | None = None
    snippet: str = ""                 # keyword search: the text around matches, words marked with HIGHLIGHT
    relevance: float | None = None    # reranker: 0..1, the same scale for every question (None = not reranked)
    position: int | None = None       # order in the paper (neighbours: small-to-big)
    neighbors: int = 0                # passages joined to this one's text by expand() (0 = the passage alone)


def or_query(question: str) -> str | None:
    """'what dose of creatine?' -> 'dose | creatine' for to_tsquery (any word may match; ranking does the rest)."""
    words = sorted(w for w in keywords([question]) if re.fullmatch(r"[a-z0-9]+", w))
    return " | ".join(words) or None


def fuse(meaning: list[int], keyword: list[int]) -> list[tuple[int, float]]:
    """Reciprocal rank fusion of two ranked id lists -> [(id, score)] best first."""
    scores: dict[int, float] = {}
    for ranked in (meaning, keyword):
        for rank, cid in enumerate(ranked, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda kv: -kv[1])


class RetrievalService:
    def __init__(self, unit_of_work: UnitOfWork, embedder: Embedder, index_version: str | None = None,
                 reranker=None, rerank_candidates: int = CANDIDATES, rerank_reorder: bool = True,
                 refill: bool = False, dynamic_k: tuple[int, int, float] | None = None):
        self.unit_of_work = unit_of_work
        self.embedder = embedder
        # only passages embedded by THIS model are compared with the question's vector (1 Dec 2026: with a local
        # model next to Gemini, two models' vectors can sit in the table; comparing them would be noise).
        # None = every passage (tests, old callers).
        self.index_version = index_version
        self.reranker = reranker                  # LocalReranker or None: scores the fused best passages
        self.rerank_candidates = rerank_candidates
        self.rerank_reorder = rerank_reorder      # False: keep the fused order, use the scores only for dynamic k
        self.refill = refill                      # diversify(refill=...): fill places the per-paper cap left empty
        self.dynamic_k = dynamic_k                # (min_k, max_k, min_relevance) or None (off): see search(dynamic=)

    async def search(self, question: str, paper_ids: list[int], k: int = 8, snippets: bool = False,
                     notes: list[str] | None = None, timings: Timings | None = None,
                     dynamic: bool = False, rerank: bool = False) -> list[Hit]:
        """Best passages. If the meaning search is unavailable (embedding quota, outage, slow), fall back to
        keyword search only and say so in `notes`: an answer with a note beats an error (measured 7.7).
        rerank: let the cross-encoder re-order and score the best candidates (~0.7 s on CPU), if there is one. Only
        Ask asks for it: it was measured there (docs/retrieval_experiments.md); the draft writer's 25+ searches a draft
        and the agent were not, and would pay the time on every search.
        dynamic (with dynamic_k set and the reranker's scores): as many passages as are relevant, between min_k and
        max(k, max_k); without scores (no reranker, or it failed) the fixed k, as if dynamic were off."""
        if not paper_ids or not question.strip():
            return []
        timings = timings or Timings()       # callers that don't measure (evals, Search page) still work
        vector = None
        with timings.stage("embed"):
            try:
                [vector] = await asyncio.wait_for(self.embedder.embed([question], "query"), timeout=EMBED_TIMEOUT)
            except (ProviderError, TimeoutError) as e:
                log.warning("meaning search unavailable, keywords only: %s", e)
                if notes is not None:
                    notes.append("meaning search was unavailable (embedding service busy): keyword search only")
        query = or_query(question)
        with timings.stage("db_search"):
            async with self.unit_of_work() as session:
                # pgvector 0.8: keep scanning the index until enough rows pass the paper filter
                await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
                meaning: list[int] = []
                if vector is not None:
                    same_model = [PaperChunk.index_version == self.index_version] if self.index_version else []
                    meaning = list(await session.scalars(
                        select(PaperChunk.id).where(PaperChunk.paper_id.in_(paper_ids), *same_model)
                        .order_by(PaperChunk.embedding.cosine_distance(vector)).limit(CANDIDATES)))
                keyword: list[int] = []
                if query:
                    tsq = func.to_tsquery("english", query)
                    keyword = list(await session.scalars(
                        select(PaperChunk.id).where(PaperChunk.paper_id.in_(paper_ids), PaperChunk.tsv.op("@@")(tsq))
                        .order_by(func.ts_rank_cd(PaperChunk.tsv, tsq).desc()).limit(CANDIDATES)))
                fused = fuse(meaning, keyword)[:CANDIDATES]
                if not fused:
                    return []
                ids = [cid for cid, _ in fused]
                columns = [PaperChunk.id, PaperChunk.paper_id, PaperChunk.kind, PaperChunk.title, PaperChunk.text,
                           PaperChunk.position]
                if snippets and query:
                    columns.append(func.ts_headline("english", PaperChunk.text, func.to_tsquery("english", query),
                                                    f"StartSel={HIGHLIGHT[0]}, StopSel={HIGHLIGHT[1]}, MaxWords=40, "
                                                    "MinWords=15, MaxFragments=2"))
                rows = {row[0]: row for row in await session.execute(select(*columns).where(PaperChunk.id.in_(ids)))}
        hits = []
        for cid, score in fused:
            row = rows[cid]
            hits.append(Hit(chunk_id=cid, paper_id=row[1], kind=row[2], title=row[3], text=row[4],
                            score=score * KIND_WEIGHT.get(row[2], 1.0),
                            meaning_rank=meaning.index(cid) + 1 if cid in meaning else None,
                            keyword_rank=keyword.index(cid) + 1 if cid in keyword else None,
                            snippet=row[6] if len(row) > 6 else row[4][:300], position=row[5]))
        hits = sorted(hits, key=lambda h: -h.score)
        if self.reranker is not None and rerank:
            with timings.stage("rerank"):
                hits = await self._rerank(question, hits)
        return self._pick(hits, k, dynamic)

    def _pick(self, hits: list[Hit], k: int, dynamic: bool) -> list[Hit]:
        """The ranked hits -> the passages sent: per-paper cap (+ refill), then dynamic k when it is on AND the
        reranker scored them; else the fixed k (a failed reranker must not change how many passages an answer gets)."""
        scored = bool(hits) and all(h.relevance is not None for h in hits[:self.rerank_candidates])
        if dynamic and self.dynamic_k is not None and scored:
            min_k, max_k, min_relevance = self.dynamic_k
            most = max(k, max_k)
            return cut(diversify(hits, most, PER_PAPER, refill=self.refill), min(min_k, most), most, min_relevance)
        return diversify(hits, k, PER_PAPER, refill=self.refill)

    async def _rerank(self, question: str, hits: list[Hit]) -> list[Hit]:
        """The cross-encoder reads the question with each of the best passages and re-orders them (introductions
        still count less). A failure keeps the fused order: reranking is an improvement, never a requirement.
        Each scored hit also gets its relevance (0..1, comparable across questions) for dynamic k; with
        rerank_reorder off, that is ALL it does (measured 1 Dec: the re-ordering itself gave no gain)."""
        head, tail = hits[:self.rerank_candidates], hits[self.rerank_candidates:]
        try:
            scores = await self.reranker.scores(question, [h.text for h in head])
        except Exception as e:                             # noqa: BLE001
            log.warning("reranking unavailable, keeping the fused order: %s", e)
            return hits
        for h, s in zip(head, scores):
            h.relevance = relevance(s)
        if not self.rerank_reorder:
            return hits
        low = min(scores)
        for h, s in zip(head, scores):                     # shifted above 0, so KIND_WEIGHT still lowers a score
            h.score = (s - low + 1e-6) * KIND_WEIGHT.get(h.kind, 1.0)
        return sorted(head, key=lambda h: -h.score) + tail

    async def expand(self, hits: list[Hit], top: int, window: int) -> list[Hit]:
        """Small-to-big (4 Dec 2026): the search matches small passages (precise), the answer reads more. The best
        `top` hits get up to `window` passages before and after them from the SAME section joined to their text
        (the chunker's 1-sentence overlap removed). A neighbour that is itself a hit is left out, so no text is
        sent twice. The quote check and the PDF highlight then work on the joined text: it is all the paper's."""
        if top <= 0 or window <= 0 or not hits:
            return hits
        wanted = [h for h in hits[:top] if h.position is not None]
        if not wanted:
            return hits
        papers = {h.paper_id for h in wanted}
        lows = {h.chunk_id: h.position - window for h in wanted}
        same_model = [PaperChunk.index_version == self.index_version] if self.index_version else []
        async with self.unit_of_work() as session:
            rows = (await session.execute(
                select(PaperChunk.id, PaperChunk.paper_id, PaperChunk.position, PaperChunk.kind, PaperChunk.title,
                       PaperChunk.text)
                .where(PaperChunk.paper_id.in_(papers), *same_model,
                       PaperChunk.position >= min(lows.values()),
                       PaperChunk.position <= max(h.position for h in wanted) + window))).all()
        by_place = {(r.paper_id, r.position): r for r in rows}
        sent = {h.chunk_id for h in hits}
        out = []
        for i, h in enumerate(hits):
            if i >= top or h.position is None:
                out.append(h)
                continue
            text, joined = h.text, 0
            same = lambda r: r is not None and r.kind == h.kind and r.title == h.title and r.id not in sent  # noqa: E731
            for p in range(h.position - 1, h.position - window - 1, -1):          # before, nearest first
                r = by_place.get((h.paper_id, p))
                if not same(r):
                    break
                text, joined = join_overlapping(r.text, text), joined + 1
            for p in range(h.position + 1, h.position + window + 1):              # after
                r = by_place.get((h.paper_id, p))
                if not same(r):
                    break
                text, joined = join_overlapping(text, r.text), joined + 1
            out.append(replace(h, text=text, neighbors=joined) if joined else h)
        return out

    async def indexed(self, paper_ids: list[int]) -> tuple[int, int]:
        """(papers with passages, passages) among these papers, counting only passages of the current model:
        papers indexed by another model must be prepared again before their meaning search works."""
        if not paper_ids:
            return 0, 0
        same_model = [PaperChunk.index_version == self.index_version] if self.index_version else []
        async with self.unit_of_work() as session:
            row = (await session.execute(
                select(func.count(func.distinct(PaperChunk.paper_id)), func.count())
                .where(PaperChunk.paper_id.in_(paper_ids), *same_model))).one()
        return int(row[0]), int(row[1])


def diversify(hits: list[Hit], k: int, per_paper: int, refill: bool = False) -> list[Hit]:
    """The best k hits with at most `per_paper` from one paper (so more papers get a say).
    refill (4 Dec 2026): when the cap leaves places empty (a question naming ONE paper searches only that paper;
    a topic of 1-2 papers), fill them with the best hits the cap skipped, in their order: the cap is there so one
    paper can't crowd out OTHERS, and without others it only shrank the answer (8 places -> 3 passages)."""
    taken: dict[int, int] = {}
    out, skipped = [], []
    for h in hits:
        if taken.get(h.paper_id, 0) < per_paper:
            out.append(h)
            taken[h.paper_id] = taken.get(h.paper_id, 0) + 1
            if len(out) == k:
                return out
        else:
            skipped.append(h)
    if refill and len(out) < k:
        order = {id(h): i for i, h in enumerate(hits)}
        out = sorted(out + skipped[:k - len(out)], key=lambda h: order[id(h)])     # back in ranked order
    return out


def relevance(score: float) -> float:
    """A cross-encoder's raw score (a logit: ms-marco gives about -11 .. +11) -> 0..1, on the same scale for every
    question, so a fixed threshold can say "relevant enough" (dynamic k). The shifted scores _rerank sorts by can't:
    they only say which passage is better than which."""
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, score))))


def cut(hits: list[Hit], min_k: int, max_k: int, min_relevance: float) -> list[Hit]:
    """Dynamic k: keep the hits whose reranker relevance reaches min_relevance, at least min_k and at most max_k.
    A hit without a relevance ranked below the reranked candidates: it counts as not relevant (only tops up to
    min_k). No scores at all (no reranker, or it failed) is the caller's case: _pick then uses the fixed k."""
    head = hits[:max_k]
    keep = {id(h) for h in head if h.relevance is not None and h.relevance >= min_relevance}
    for h in head:                                  # too few relevant: the best of the rest, in order, up to min_k
        if len(keep) >= min_k:
            break
        keep.add(id(h))
    return [h for h in head if id(h) in keep]       # the order stays (fused, or reranked)


def join_overlapping(first: str, second: str) -> str:
    """Two neighbouring passages as one text. The chunker repeats a passage's last sentence at the start of the next
    (1-sentence overlap): drop the repeat instead of showing it twice."""
    head = sentences(second)[:1]
    if head and first.rstrip().endswith(head[0]):
        rest = second.strip()[len(head[0]):].lstrip() if second.strip().startswith(head[0]) else second.strip()
        return f"{first.rstrip()} {rest}".strip()
    return f"{first.rstrip()} {second.strip()}"
