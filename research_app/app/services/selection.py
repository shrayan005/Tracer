"""
Selection: turn screening + trust into ONE score per paper, then pick a varied best few.
Pure code (no LLM, no database): deterministic, explainable, easy to test.

1. Gate:      drop retracted papers and papers that are not relevant enough.
2. Score:     weighted mix of relevance, trust, recency and three search signals (similarity to the brief,
              place in the screening order, seed papers citing it) (0..1).
3. Balanced:  best score first -> a SHORTLIST, but near-duplicates of a picked paper wait, at most
              MAX_REVIEW_SHARE of the places go to reviews while primary studies are left, and one place among
              the final ones is kept for the best relevant systematic review / meta-analysis (if there is one).
4. Full text: from the shortlist, papers whose full text we could actually READ come first; abstract-only
              papers only fill places that are left (prefer_full_text, after the full texts were fetched).
"""

from dataclasses import dataclass, field
from datetime import date

from app.domain.schemas import Candidate, FieldFamily, PaperRecord, PaperScreening, TrustAssessment
from app.services.prefilter import CITATION_SOURCE, keywords
from app.services.trust import assess_trust

# Policy as data: change the numbers here, not the logic. They add up to 1.0.
# 30 Nov 2026 (search-recall replay on saved verdicts, dev cases creatine + triceps): relevance 0.50 -> 0.55 and
# recency 0.10 -> 0.05 (a 2003 trial that answers the question beat by a 2025 side study on recency alone), the
# review limit (creatine: meta-analyses and reviews, score ~0.83, took 7 of the 10 places and pushed out the
# primary trials the reviews themselves are built on: gold shortlisted 3 -> 6 of 29, selected 2 -> 5) and no MMR
# penalty below near-duplicate overlap (triceps shortlisted 8 -> 9 of 15).
# Live, 6 dev cases (old code patched in vs new, same day): gold shortlisted 26 -> 29-30 of 146, selected 25 -> 25-26;
# reviews among the 10 selected for creatine 5 -> 3. Ties among 10/10 trials (mindful_students) can swap one paper.
# 1 Dec 2026 (selection quality on the 6 dev recall cases, saved verdicts, evals: selection_quality): the 0-10
# relevance ties a lot (mindful_students: 25 of 39 relevant papers at 10/10), and citations per year and "has an
# open-access link" pulled reviews and famous side studies above the trials that answer the question. Three
# search signals the run already has break the ties: similarity to the brief (as a percentile among the screened
# papers), the place in the screening order (words + similarity + citation links) and how many seed papers of
# citation chasing cite the paper. Grid search over the weights, leave-one-case-out: gold among the final 10
# 28 -> 32 of the 6 held-out cases (nDCG 0.56 -> 0.69); these weights: 28 -> 35 in-sample, every case +0..2,
# none worse; a +-0.05 change of any weight keeps 32-36. Citations and full text dropped to 0 (full text still
# decides later: prefer_full_text). An LLM rerank of the top 25 (one call, ~3-5k tokens) did not beat this: 33-35.
WEIGHTS = {"relevance": 0.50, "trust": 0.20, "recency": 0.05,
           "similarity": 0.10, "search_rank": 0.10, "seed_links": 0.05}
MIN_RELEVANCE = 6            # normal gate
RELAXED_MIN_RELEVANCE = 5    # used only if too few papers pass the normal gate
RECENCY_YEARS = 15           # a paper this old (or older) gets 0 for recency
DUPLICATE_AT = 0.45          # keyword overlap >= this with a picked paper = near-duplicate: it waits
REVIEW_TYPES = frozenset({"meta_analysis", "systematic_review", "narrative_review"})
# Reviews (1 Dec 2026): gold holds primary studies only, so reviews were judged by composition. With 3 of 12,
# 3 of the final 10 were reviews in 3 of 6 dev cases (creatine: 2 of them narrative). 2 of 12 + a floor of one
# systematic review / meta-analysis gives 2, 2, 2, 1, 1, 0 (triceps has none): 1-2 reviews for context. Cost
# against gold: 35 -> 34 (the floor puts a meta-analysis in mindful_students' 10th place).
MAX_REVIEW_SHARE = 0.2       # most reviews in the shortlist, as a share of its places (12 -> 2; 1.0 = no limit)
FLOOR_REVIEW_TYPES = frozenset({"meta_analysis", "systematic_review"})
REVIEW_FLOOR_RELEVANCE = 7   # the floor's review must be at least this relevant (None: no floor)
SEED_LINKS_CAP = 6           # seed papers citing a paper counted at most (6 = full marks)


@dataclass(frozen=True)
class SearchSignals:
    """What the search knows about a screened paper, beyond its screening (all optional, 0 when unknown)."""
    similarity: float = 0.0   # 0..1: share of the screened papers it is at least as similar to the brief as
    rank: float = 0.0         # 0..1: place in the screening order (1 = first)
    seed_links: int = 0       # seed papers of citation chasing that cite it (or that it cites)


def search_signals(kept: list[Candidate], screened: list[int],
                   similarities: dict[int, float] | None = None) -> dict[int, SearchSignals]:
    """SearchSignals for the screened indexes of `kept` (the candidates in screening order, best first).
    `similarities`: {index: cosine similarity to the brief}, e.g. from ScreeningService.similarities (cached)."""
    sims = sorted((similarities or {}).values())

    def percentile(i: int) -> float:
        if not sims or i not in similarities:
            return 0.0
        return sum(x <= similarities[i] for x in sims) / len(sims)
    n = max(1, len(kept))
    return {i: SearchSignals(similarity=percentile(i), rank=1 - i / n,
                             seed_links=sum(f.source == CITATION_SOURCE for f in kept[i].found_by))
            for i in screened if i < len(kept)}


@dataclass
class ScoredPaper:
    index: int                        # position in the input list (so we can find the Candidate again)
    paper: PaperRecord
    screening: PaperScreening
    trust: TrustAssessment
    score: float
    parts: dict[str, float]           # each weighted part, so the report can explain the score


@dataclass
class Selection:
    picked: list[ScoredPaper]
    warnings: list[str] = field(default_factory=list)
    passed_over: dict[int, str] = field(default_factory=dict)   # index -> why a paper past the gate was not picked
    considered: list[ScoredPaper] = field(default_factory=list)  # every paper past the gate (picked or not)
    review_limit: int | None = None                             # most reviews allowed among the picked


def score_paper(paper: PaperRecord, screening: PaperScreening, trust: TrustAssessment,
                today: date | None = None, signals: SearchSignals | None = None) -> tuple[float, dict[str, float]]:
    today = today or date.today()
    signals = signals or SearchSignals()
    age = today.year - paper.year if paper.year else RECENCY_YEARS
    raw = {
        "relevance": screening.relevance / 10,
        "trust": trust.level / 5,
        "recency": max(0.0, 1 - age / RECENCY_YEARS),
        "similarity": signals.similarity,
        "search_rank": signals.rank,
        "seed_links": min(signals.seed_links, SEED_LINKS_CAP) / SEED_LINKS_CAP,
    }
    parts = {name: round(WEIGHTS[name] * value, 4) for name, value in raw.items()}
    return round(sum(parts.values()), 4), parts


def similarity(a: PaperRecord, b: PaperRecord) -> float:
    """Jaccard overlap of keywords (0 = nothing shared, 1 = same words)."""
    ka = keywords([a.title, a.abstract or ""])
    kb = keywords([b.title, b.abstract or ""])
    if not ka or not kb:
        return 0.0
    return len(ka & kb) / len(ka | kb)


def is_review(s: ScoredPaper) -> bool:
    return s.screening.study_type in REVIEW_TYPES


def review_cap(k: int) -> int:
    """Most reviews among k picked papers (at least 1)."""
    return max(1, int(k * MAX_REVIEW_SHARE))


def floor_review(s: ScoredPaper) -> bool:
    """A review that may take the floor place: a systematic review / meta-analysis, relevant enough."""
    return (REVIEW_FLOOR_RELEVANCE is not None and s.screening.study_type in FLOOR_REVIEW_TYPES
            and s.screening.relevance >= REVIEW_FLOOR_RELEVANCE)


def select_diverse(scored: list[ScoredPaper], k: int, max_reviews: int | None = None,
                   review_floor_at: int | None = None) -> list[ScoredPaper]:
    """Best score first, with two rules that only make a paper WAIT (it is still picked if places are left):
    - a near-duplicate of a paper already picked (keyword overlap >= DUPLICATE_AT: the same trial reported
      twice, overlapping reviews) waits until no other paper is left;
    - once `max_reviews` reviews are picked, further reviews wait while primary studies are left.
    And one rule that moves a paper UP: if place `review_floor_at` is reached without a systematic review or
    meta-analysis, the best relevant one (floor_review) takes that place (users want one for context).
    Papers on the same topic always share many words (creatine: median overlap 0.12, max 0.37 between different
    studies), so overlap below DUPLICATE_AT costs nothing: the old MMR penalty on it reshuffled on-topic trials.
    Checked 1 Dec 2026: no pair of relevant papers in the 6 dev cases was the same trial twice under this
    threshold (title overlap up to 0.91 for a trial and its follow-up, which never both reached the 10), and the
    closest pair by the same first author (creatine, older men 2002 vs older women 2007) is two gold trials."""
    remaining = sorted(scored, key=lambda s: -s.score)
    picked: list[ScoredPaper] = []
    while remaining and len(picked) < k:
        if (review_floor_at is not None and len(picked) == review_floor_at - 1
                and not any(s.screening.study_type in FLOOR_REVIEW_TYPES for s in picked)
                and (max_reviews is None or sum(map(is_review, picked)) < max_reviews)):
            floor = [s for s in remaining if floor_review(s)]
            if floor:
                picked.append(floor[0])              # remaining is sorted: the best one
                remaining.remove(floor[0])
                continue
        reviews_full = max_reviews is not None and sum(map(is_review, picked)) >= max_reviews
        primary_left = any(not is_review(s) for s in remaining)

        def key(s: ScoredPaper) -> tuple[bool, bool, float]:
            duplicate = any(similarity(s.paper, p.paper) >= DUPLICATE_AT for p in picked)
            return reviews_full and primary_left and is_review(s), duplicate, -s.score
        best = min(remaining, key=key)
        picked.append(best)
        remaining.remove(best)
    return picked


def why_not_picked(s: ScoredPaper, picked: list[ScoredPaper], max_reviews: int | None) -> str:
    """Why a paper that passed the relevance gate is not among `picked` (for run_stats and the recall eval)."""
    cutoff = min((p.score for p in picked), default=0.0)
    if max_reviews is not None and is_review(s) and sum(map(is_review, picked)) >= max_reviews and s.score > cutoff:
        return f"review limit: {max_reviews} reviews already picked (score {s.score:.3f})"
    closest = max(picked, key=lambda p: similarity(s.paper, p.paper), default=None)
    if closest is not None and similarity(s.paper, closest.paper) >= DUPLICATE_AT:
        return (f"near-duplicate of \"{closest.paper.title[:60]}\" "
                f"(keyword overlap {similarity(s.paper, closest.paper):.2f})")
    return f"score {s.score:.3f} below the lowest picked {cutoff:.3f}"


def select_best(papers: list[PaperRecord], screenings: dict[int, PaperScreening],
                field: FieldFamily = "general", k_max: int = 10, k_min: int = 5,
                today: date | None = None, signals: dict[int, SearchSignals] | None = None,
                k_final: int | None = None) -> Selection:
    """Entry point: trust -> gate -> score -> balanced pick. `screenings` is the output of ScreeningService.screen.
    `signals`: search_signals() per index (missing: all 0). `k_final`: how many of the `k_max` picked are kept in
    the end (the review floor applies to them; default k_max)."""
    warnings: list[str] = []
    scored: list[ScoredPaper] = []
    for i, screening in screenings.items():
        paper = papers[i]
        trust = assess_trust(paper, screening.study_type, field, today)
        if trust.level == 0:
            continue                                          # retracted: never selected
        score, parts = score_paper(paper, screening, trust, today, (signals or {}).get(i))
        scored.append(ScoredPaper(i, paper, screening, trust, score, parts))

    passing = [s for s in scored if s.screening.relevance >= MIN_RELEVANCE]
    if len(passing) < k_min:
        passing = [s for s in scored if s.screening.relevance >= RELAXED_MIN_RELEVANCE]
        warnings.append(f"fewer than {k_min} clearly relevant papers; included partly relevant ones "
                        f"(relevance >= {RELAXED_MIN_RELEVANCE})")
    if len(passing) < k_min:
        warnings.append(f"only {len(passing)} relevant papers found; try a broader topic")

    cap = review_cap(k_max) if MAX_REVIEW_SHARE < 1 else None
    picked = select_diverse(passing, k_max, max_reviews=cap, review_floor_at=min(k_final or k_max, k_max))
    chosen = {s.index for s in picked}
    passed_over = {s.index: why_not_picked(s, picked, cap) for s in passing if s.index not in chosen}
    return Selection(picked=picked, warnings=warnings, passed_over=passed_over, considered=passing, review_limit=cap)


def selection_stats(shortlist: Selection, picked: list[ScoredPaper], limit: int = 15) -> dict:
    """For run_stats: the policy, every shortlisted paper (score, design, selected or not) and the best papers that
    passed the relevance gate but missed the shortlist, each with WHY (so a lost paper can be explained later)."""
    chosen = {s.index for s in picked}
    by_index = {s.index: s for s in shortlist.considered}

    def row(s: ScoredPaper) -> dict:
        return {"title": s.paper.title[:120], "year": s.paper.year, "relevance": s.screening.relevance,
                "study_type": s.screening.study_type, "trust": s.trust.level, "score": s.score}
    missed = sorted(shortlist.passed_over, key=lambda i: -by_index[i].score)[:limit]
    return {
        "weights": dict(WEIGHTS), "min_relevance": MIN_RELEVANCE, "review_limit": shortlist.review_limit,
        "shortlist": [{**row(s), "place": k, "selected": s.index in chosen} for k, s in enumerate(shortlist.picked, 1)],
        "passed_over": [{**row(by_index[i]), "why": shortlist.passed_over[i]} for i in missed],
    }


def prefer_full_text(shortlist: list[ScoredPaper], with_text: set[int], k: int) -> Selection:
    """The final `k` papers from a shortlist (best first). `with_text`: indexes of the papers whose full text
    was downloaded AND extracted. Those come first; the best abstract-only papers fill the places left, with a
    warning. The shortlist's order is kept, so the rank still means "best", not "has full text"."""
    readable = [s.index for s in shortlist if s.index in with_text][:k]
    fill = [s.index for s in shortlist if s.index not in with_text][:k - len(readable)]
    chosen = set(readable) | set(fill)
    picked = [s for s in shortlist if s.index in chosen]
    warnings = []
    if fill:
        warnings.append(f"only {len(readable)} of {len(picked)} selected papers have a readable free full text; "
                        f"{len(fill)} are abstract only")
    return Selection(picked=picked, warnings=warnings)
