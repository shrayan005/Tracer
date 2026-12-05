"""
Cheap pre-filter (pure code, no LLM, instant): keep the most promising candidates
before the expensive LLM screening.

Measured: screening all ~150 candidates needs ~50k tokens, about 6 minutes on Groq's free tier
(8,000 tokens/minute). Pre-filtering to ~40 makes screening take seconds.
"""

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.common.logging import get_logger
from app.domain.errors import ProviderError
from app.domain.schemas import Candidate, PaperRecord

log = get_logger(__name__)

STOPWORDS = {"the", "of", "and", "in", "a", "an", "to", "for", "on", "with", "by", "review", "study",
             "analysis", "effects", "effect", "during", "using", "based"}


def keywords(texts: list[str]) -> set[str]:
    """Meaningful lowercase words (3+ letters, not stopwords) from some texts."""
    words: set[str] = set()
    for text in texts:
        words |= {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOPWORDS}
    return words


# Why the best single query counts most (24 Nov 2026, search agent): with ~11 queries (plan + agent) the
# union of their words is ~25 terms, and a raw overlap rewards long titles/abstracts that touch many of
# them. A short exact title like "Acute Creatine Supplementation in Older Men" matched its own query
# fully but ranked 76th. Measured offline on 2 agent searches (creatine gold): gold papers in the top 20
# 5->8 and 4->6, top 40 9->14 and 8->11; without the agent: unchanged (5 and 6).
# Re-measured 30 Nov 2026 (search-recall trace, both cases, 4 search configs, gold ranks among all candidates):
# this score kept 77 of the 94 gold papers found in its top 40, 85 in its top 60. Tried instead (top 40 / top 60):
# BM25 over title + abstract with topic, brief and queries as the query 55 / 68; synonyms for age and sex words
# (elderly = older, males = men) 73 / 85; found-by weight 0.75 instead of 1.5: 69 / 85; query matches in the
# abstract too 68 / 80; + topic-word coverage of title + abstract 77 / 87 (a tie at 40, too small to switch).
# The losses were the keep budget, not the ranking: PREFILTER_KEEP 40 -> 60 (config.py).
# Citation chasing (snowball.py, 30 Nov 2026) adds ~250 candidates a run whose titles often miss the query words
# ("men 55-75 yr"): each seed paper pointing to one adds CITATION_WEIGHT x (0.5 + its best query match), at most
# CITATION_CAP seeds. Measured on the 6 dev recall cases (keep 60): gold kept 47 -> 72 of 146 with chasing; without
# the citation term, chasing kept only 53 (the new papers crowded the old ones out). A flat +weight per seed kept
# 68, this match-scaled one 72. Also tried: found-by weight 0.75 + topic-word share of the title x10 + weight 6:
# 76, but mixed per case (2 cases lost papers), so not taken; stemming plurals and abstract matches: +0-2.
BEST_QUERY_WEIGHT = 20       # a title holding every word of one query gets +20
OVERLAP_CAP = 12             # the "many scattered words" bonus is capped
CITATION_SOURCE = "citations"   # snowball.py's found_by source: one entry per seed paper pointing to a candidate
# ...and its similar-articles step (3 Dec 2026): a seed listing a paper among its PubMed similar articles counts
# like a seed citing it (the same weight and cap, together). The shared-foundations rule below counts citations only.
SEED_SOURCES = (CITATION_SOURCE, "similar")
CITATION_WEIGHT = 4.0        # per seed pointing to a paper
CITATION_CAP = 3             # seeds counted at most
# Shared foundations (1 Dec 2026): "Attention Is All You Need" was found by citation chasing for the topic
# "transformer" (7 of 12 seed papers cite it, 128k citations) but ranked #113 of 333 by words (its title has no
# query word; the citation term above counts 3 seeds at most, halved without a title match) and never reached
# screening. A paper most of the field's best papers cite is a foundation whatever its title says: up to
# CONSENSUS_MAX of them, each cited by >= CONSENSUS_LINKS seed papers, go first in the screening order (the
# LLM still judges them: an off-topic classic, e.g. an optimizer paper every field cites, is screened out).
# 4 Dec 2026 (Docker run, "Transformers"): it was missed again. 21 candidates had >= 4 links; the 5 places went to
# the most-linked (ResNet, RoBERTa, ViT, BERT: 7; DeiT: 6) and it (5 links, 130k citations) was left out. Now the
# foundations are ranked by links x log(citations) and 8 are promoted (it comes 6th). They are also PROTECTED from
# the screening gate (Ranking.foundations): the gate had thrown out BERT and RoBERTa without an LLM call.
CONSENSUS_LINKS = 4          # of ~12 seeds (snowball.py): a third of the field's best papers cite it
CONSENSUS_MAX = 8            # promoted at most per run (they cost a screening place each)
SEMANTIC_WEIGHT = 1.0        # combined ranking: similarity weight vs the word score, both standardised (config.py
                             # SEMANTIC_RANK_*: creatine top-60 gold 21 -> 23 of 25, top-20 7 -> 9; weights 0.5-2 tie)


def best_query_match(title_words: set[str], query_words: list[set[str]]) -> float:
    """Share (0..1) of the best-matching query's words that appear in the title."""
    return max((len(q & title_words) / len(q) for q in query_words if q), default=0.0)


def word_scores(candidates: list[Candidate], queries: list[str]) -> list[float]:
    """Each candidate's cheap word score (query match, found-by count, citation links, impact, abstract)."""
    terms = keywords(queries)
    query_words = [keywords([q]) for q in queries]

    def score(candidate: Candidate) -> float:
        paper = candidate.paper
        title_words = keywords([paper.title])
        text_words = title_words | keywords([paper.abstract or ""])
        overlap = len(terms & title_words) * 2 + len(terms & text_words)   # title matches count double
        links = sum(1 for f in candidate.found_by if f.source in SEED_SOURCES)
        best = best_query_match(title_words, query_words)
        return (BEST_QUERY_WEIGHT * best
                + min(overlap, OVERLAP_CAP)
                + (len(candidate.found_by) - links) * 1.5   # found by more queries/sources
                # pointed to by more seed papers; counts more when the title also matches a query
                + CITATION_WEIGHT * min(links, CITATION_CAP) * (0.5 + best)
                + math.log1p(paper.citation_count or 0) * 0.5   # some impact, without letting giants dominate
                + (1.0 if paper.abstract else 0.0))        # an abstract makes screening reliable

    return [score(c) for c in candidates]


def prefilter(candidates: list[Candidate], queries: list[str], keep: int = 40) -> list[Candidate]:
    """Rank candidates by cheap word signals and keep the top `keep` (shared foundations first)."""
    scores = word_scores(candidates, queries)
    order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
    return promote_foundations([candidates[i] for i in order])[:keep]


def seed_links(candidate: Candidate) -> int:
    """How many seed papers of citation chasing point to this candidate (cite it, or are cited by it)."""
    return sum(1 for f in candidate.found_by if f.source == CITATION_SOURCE)


def foundation_weight(candidate: Candidate) -> float:
    """How strongly a shared foundation stands out: seed links x log(citations)."""
    return seed_links(candidate) * math.log1p(candidate.paper.citation_count or 0)


def pick_foundations(ranked: list[Candidate], min_links: int = CONSENSUS_LINKS,
                     most: int = CONSENSUS_MAX) -> list[Candidate]:
    """The shared foundations: candidates pointed to by at least `min_links` seed papers, strongest first, at
    most `most` (ties keep the ranking's order)."""
    return sorted((c for c in ranked if seed_links(c) >= min_links), key=foundation_weight, reverse=True)[:most]


def promote_foundations(ranked: list[Candidate], min_links: int = CONSENSUS_LINKS,
                        most: int = CONSENSUS_MAX) -> list[Candidate]:
    """`ranked` (best first) with its shared foundations (pick_foundations) moved to the front. Everything else
    keeps its order."""
    core = pick_foundations(ranked, min_links, most)
    chosen = {id(c) for c in core}
    return core + [c for c in ranked if id(c) not in chosen]


def _standardise(values: list[float]) -> list[float]:
    """(x - mean) / spread within this run: word scores (0..~45) and similarities (~0.5..0.85) on one scale."""
    if not values:
        return []
    mean = sum(values) / len(values)
    spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    return [(v - mean) / spread if spread else 0.0 for v in values]


def combined_scores(candidates: list[Candidate], queries: list[str], similarities: list[float | None],
                    weight: float = SEMANTIC_WEIGHT) -> list[float]:
    """Word score + `weight` x embedding similarity to the brief, both standardised within the run.
    A candidate without a similarity (not embedded) gets the run's lowest one: it can still rank by its words."""
    known = [s for s in similarities if s is not None]
    floor = min(known, default=0.0)
    sims = _standardise([floor if s is None else s for s in similarities])
    return [w + weight * s for w, s in zip(_standardise(word_scores(candidates, queries)), sims)]


def semantic_prefilter(candidates: list[Candidate], queries: list[str], similarities: list[float | None],
                       keep: int = 40, weight: float = SEMANTIC_WEIGHT) -> list[Candidate]:
    """Rank by the combined score and keep the top `keep`, best first (screening goes in this order)."""
    scores = combined_scores(candidates, queries, similarities, weight)
    order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
    return [candidates[i] for i in order[:keep]]


Similarity = Callable[[list[PaperRecord]], Awaitable[list[float]]]


@dataclass(frozen=True)
class SemanticRank:
    """Settings of the semantic ranking (config.py SEMANTIC_RANK_*)."""
    weight: float = SEMANTIC_WEIGHT
    pool: int | None = 150
    timeout_s: float | None = 180


def semantic_rank_options(settings) -> SemanticRank | None:
    """From the app settings (config.py SEMANTIC_RANK_*); None = the word prefilter only. It embeds with the
    screening gate's embedder, so it needs the gate on and a Gemini key."""
    if not (settings.semantic_rank_enabled and settings.screen_gate_enabled
            and ((getattr(settings, "screening_embedding_provider", None)
                  or getattr(settings, "embedding_provider", "gemini")) == "local" or settings.gemini_api_key)):
        return None
    return SemanticRank(weight=settings.semantic_rank_weight, pool=settings.semantic_rank_pool,
                        timeout_s=settings.semantic_rank_timeout_seconds)


@dataclass
class Ranking:
    kept: list[Candidate]             # best first: the screening order
    semantic: bool                    # False: the word prefilter (no embedder, or embedding failed)
    embedded: int = 0                 # candidates compared with the brief
    error: str | None = None          # why the semantic ranking was not used
    foundations: int = 0              # the first this many of `kept` are shared foundations (the gate keeps them)


async def rank_for_screening(candidates: list[Candidate], queries: list[str], keep: int,
                             similar: Similarity | None = None, *, pool: int | None = None,
                             weight: float = SEMANTIC_WEIGHT, timeout_s: float | None = None) -> Ranking:
    """The candidates to screen, best first. With `similar` (title + abstract -> similarity to the brief, e.g.
    ScreeningService.similarities): the word score's best `pool` are embedded and ranked by the combined score;
    the rest keep their word order below them. Any embedding failure or timeout falls back to the word prefilter."""
    if similar is None or not candidates:
        return with_foundations(Ranking(prefilter(candidates, queries, keep), semantic=False))
    words = word_scores(candidates, queries)
    by_words = sorted(range(len(candidates)), key=lambda i: words[i], reverse=True)
    head = by_words[:pool] if pool else by_words
    try:
        work = similar([candidates[i].paper for i in head])
        sims = await (asyncio.wait_for(work, timeout_s) if timeout_s else work)
    except (ProviderError, RuntimeError, TimeoutError) as e:    # the ranking is an improvement, never a failure
        log.warning("semantic ranking unavailable, using the word prefilter: %s", e or type(e).__name__)
        return with_foundations(Ranking(prefilter(candidates, queries, keep), semantic=False,
                                        error=str(e) or type(e).__name__))
    pool_candidates = [candidates[i] for i in head]
    ranked = semantic_prefilter(pool_candidates, queries, sims, keep=len(pool_candidates), weight=weight)
    ranked += [candidates[i] for i in by_words[len(head):]]
    return with_foundations(Ranking(promote_foundations(ranked)[:keep], semantic=True, embedded=len(head)))


def with_foundations(ranking: Ranking) -> Ranking:
    """Counts the shared foundations at the front of `kept` (promote_foundations put them there)."""
    ranking.foundations = len(pick_foundations(ranking.kept))
    return ranking
