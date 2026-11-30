"""
Selection: turn screening + trust into ONE score per paper, then pick a varied best few.
Pure code (no LLM, no database): deterministic, explainable, easy to test.

1. Gate:      drop retracted papers and papers that are not relevant enough.
2. Score:     weighted mix of relevance, trust, citations, recency, full text (0..1).
3. Balanced:  best score first -> a SHORTLIST, but near-duplicates of a picked paper wait, and at most
              MAX_REVIEW_SHARE of the places go to reviews while primary studies are left.
4. Full text: from the shortlist, papers whose full text we could actually READ come first; abstract-only
              papers only fill places that are left (prefer_full_text, after the full texts were fetched).
"""

import math
from dataclasses import dataclass, field
from datetime import date

from app.domain.schemas import FieldFamily, PaperRecord, PaperScreening, TrustAssessment
from app.services.prefilter import keywords
from app.services.trust import assess_trust, citations_per_year

# Policy as data: change the numbers here, not the logic. They add up to 1.0.
# 30 Nov 2026 (search-recall replay on saved verdicts, dev cases creatine + triceps): relevance 0.50 -> 0.55 and
# recency 0.10 -> 0.05 (a 2003 trial that answers the question beat by a 2025 side study on recency alone), the
# review limit (creatine: meta-analyses and reviews, score ~0.83, took 7 of the 10 places and pushed out the
# primary trials the reviews themselves are built on: gold shortlisted 3 -> 6 of 29, selected 2 -> 5) and no MMR
# penalty below near-duplicate overlap (triceps shortlisted 8 -> 9 of 15).
# Live, 6 dev cases (old code patched in vs new, same day): gold shortlisted 26 -> 29-30 of 146, selected 25 -> 25-26;
# reviews among the 10 selected for creatine 5 -> 3. Ties among 10/10 trials (mindful_students) can swap one paper.
WEIGHTS = {"relevance": 0.55, "trust": 0.25, "citations": 0.10, "recency": 0.05, "full_text": 0.05}
MIN_RELEVANCE = 6            # normal gate
RELAXED_MIN_RELEVANCE = 5    # used only if too few papers pass the normal gate
CITATIONS_PER_YEAR_CAP = 50  # 50+ citations/year counts as "full marks"
RECENCY_YEARS = 15           # a paper this old (or older) gets 0 for recency
DUPLICATE_AT = 0.45          # keyword overlap >= this with a picked paper = near-duplicate: it waits
REVIEW_TYPES = frozenset({"meta_analysis", "systematic_review", "narrative_review"})
MAX_REVIEW_SHARE = 0.25      # most reviews in the shortlist, as a share of its places (12 -> 3; 1.0 = no limit)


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
                today: date | None = None) -> tuple[float, dict[str, float]]:
    today = today or date.today()
    per_year = citations_per_year(paper, today) or 0.0
    age = today.year - paper.year if paper.year else RECENCY_YEARS
    raw = {
        "relevance": screening.relevance / 10,
        "trust": trust.level / 5,
        "citations": min(math.log1p(per_year) / math.log1p(CITATIONS_PER_YEAR_CAP), 1.0),
        "recency": max(0.0, 1 - age / RECENCY_YEARS),
        "full_text": 1.0 if (paper.is_open_access or paper.pdf_url) else 0.0,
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


def select_diverse(scored: list[ScoredPaper], k: int, max_reviews: int | None = None) -> list[ScoredPaper]:
    """Best score first, with two rules that only make a paper WAIT (it is still picked if places are left):
    - a near-duplicate of a paper already picked (keyword overlap >= DUPLICATE_AT: the same trial reported
      twice, overlapping reviews) waits until no other paper is left;
    - once `max_reviews` reviews are picked, further reviews wait while primary studies are left.
    Papers on the same topic always share many words (creatine: median overlap 0.12, max 0.37 between different
    studies), so overlap below DUPLICATE_AT costs nothing: the old MMR penalty on it reshuffled on-topic trials."""
    remaining = sorted(scored, key=lambda s: -s.score)
    picked: list[ScoredPaper] = []
    while remaining and len(picked) < k:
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
                today: date | None = None) -> Selection:
    """Entry point: trust -> gate -> score -> balanced pick. `screenings` is the output of ScreeningService.screen."""
    warnings: list[str] = []
    scored: list[ScoredPaper] = []
    for i, screening in screenings.items():
        paper = papers[i]
        trust = assess_trust(paper, screening.study_type, field, today)
        if trust.level == 0:
            continue                                          # retracted: never selected
        score, parts = score_paper(paper, screening, trust, today)
        scored.append(ScoredPaper(i, paper, screening, trust, score, parts))

    passing = [s for s in scored if s.screening.relevance >= MIN_RELEVANCE]
    if len(passing) < k_min:
        passing = [s for s in scored if s.screening.relevance >= RELAXED_MIN_RELEVANCE]
        warnings.append(f"fewer than {k_min} clearly relevant papers; included partly relevant ones "
                        f"(relevance >= {RELAXED_MIN_RELEVANCE})")
    if len(passing) < k_min:
        warnings.append(f"only {len(passing)} relevant papers found; try a broader topic")

    cap = review_cap(k_max) if MAX_REVIEW_SHARE < 1 else None
    picked = select_diverse(passing, k_max, max_reviews=cap)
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
