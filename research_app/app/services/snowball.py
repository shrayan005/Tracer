"""
Citation chasing ("snowballing"): after the keyword search, follow the citations of the best papers found.

This is how systematic reviewers find studies a keyword search misses: a study titled "Effects of creatine
supplementation and exercise training on fitness in men 55-75 yr" shares few words with "creatine supplementation
and muscle strength in older adults", but every review of that topic cites it. So:

    seeds      the best-matching papers found so far (prefilter order, title names the topic's core term),
               reviews first: a review's reference list is an expert-made list of the topic's studies
    backward   the works the seeds cite (one OpenAlex request for all reference lists, then the most-cited
               new ones looked up, 50 per request)
    forward    the works that cite the seeds (one request, ranked by OpenAlex relevance to the core term)

Every (seed, paper) link becomes one record with source "citations", so after merging a paper's found_by
holds one entry per seed pointing to it; the prefilter counts them ("pointed to by N seeds").
Measured on the 6 dev search-recall cases (30 Nov 2026, same stored queries, keep 60; config.py SNOWBALL_*):
found recall 0.37 -> 0.60, kept by the prefilter 0.32 -> 0.49, for 5 more OpenAlex requests and ~3-4 s a run.
Seeds reviews-first beat best-match-first (found 0.60 vs 0.54 with 4 reviews at most, 0.52 with none).
"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field

from app.common.logging import get_logger
from app.domain.errors import SourceError
from app.domain.schemas import Candidate, PaperRecord
from app.services.dedupe import record_keys
from app.services.prefilter import prefilter

log = get_logger(__name__)

SOURCE = "citations"
BACKWARD = "references of "       # found_by query of a backward link: "references of W123"
FORWARD = "cites "                # found_by query of a forward link: "cites W123"


def citation_links(candidate: Candidate) -> int:
    """How many seed papers point to this candidate (backward or forward)."""
    return sum(1 for f in candidate.found_by if f.source == SOURCE)


@dataclass
class SnowballResult:
    records: list[PaperRecord] = field(default_factory=list)
    seeds: list[str] = field(default_factory=list)       # seed titles (shown as progress)
    requests: int = 0
    new_papers: int = 0                                   # records for papers not found before
    errors: list[str] = field(default_factory=list)


def _is_review(paper: PaperRecord) -> bool:
    title = paper.title.lower()
    return paper.publication_type == "review" or "review" in title or "meta-analys" in title


def choose_seeds(candidates: list[Candidate], queries: list[str], core: str | None, limit: int,
                 reviews: int, exclude: set[str], pool: int = 40) -> list[Candidate]:
    """Up to `reviews` reviews, then the best other papers, from the prefilter's top `pool`; a seed names the
    core term in its title and none of its keys is in `exclude` (the eval's gold-source reviews)."""
    ranked = prefilter(candidates, queries, keep=pool)

    def usable(c: Candidate) -> bool:
        if not c.paper.openalex_id or exclude & set(record_keys(c.paper)):
            return False
        return core is None or core in c.paper.title.lower()

    ok = [c for c in ranked if usable(c)]
    picked = [c for c in ok if _is_review(c.paper)][:reviews]
    picked += [c for c in ok if c not in picked][:max(0, limit - len(picked))]
    return picked


def exclusion_keys(papers: list[PaperRecord]) -> set[str]:
    return {k for p in papers for k in record_keys(p)}


class CitationChaser:
    """Backward + forward citation chasing over OpenAlex (`openalex` = OpenAlexClient or a fake)."""

    def __init__(self, openalex, seeds: int = 12, seed_reviews: int = 12, max_references: int = 150,
                 min_references: int = 1, citing: int = 50):
        self.openalex = openalex
        self.seeds = seeds                       # seed papers at most
        self.seed_reviews = seed_reviews         # of which reviews at most (picked first)
        self.max_references = max_references     # new referenced works looked up at most (most-cited first)
        self.min_references = min_references     # ...and only those cited by at least this many seeds
        self.citing = citing                     # citing works requested (one request; 0 = no forward step)

    async def chase(self, candidates: list[Candidate], queries: list[str], core: str | None,
                    exclude: set[str] | None = None) -> SnowballResult:
        result = SnowballResult()
        seeds = choose_seeds(candidates, queries, core, self.seeds, self.seed_reviews, exclude or set())
        if not seeds:
            return result
        result.seeds = [s.paper.title for s in seeds]
        seed_ids = [s.paper.openalex_id for s in seeds]
        known = {c.paper.openalex_id: c.paper for c in candidates if c.paper.openalex_id}
        excluded = exclude or set()

        # backward (reference lists -> the works they cite) and forward (works citing the seeds) don't depend on
        # each other: they run AT THE SAME TIME (the job timeline showed them one after another, ~10 s)
        backward, forward = await asyncio.gather(self._backward(seed_ids, known, result),
                                                 self._forward(seed_ids, core, result))
        result.records = backward + forward
        result.records = [r for r in result.records if not excluded & set(record_keys(r))] if excluded \
            else result.records
        result.new_papers = len({r.openalex_id for r in result.records if r.openalex_id not in known})
        log.info("citation chasing: %d seeds, %d links, %d new papers, %d requests", len(seeds),
                 len(result.records), result.new_papers, result.requests)
        return result

    async def _backward(self, seed_ids: list[str], known: dict, result: "SnowballResult") -> list[PaperRecord]:
        """The seeds' reference lists (one request), then the new works most seeds cite."""
        records: list[PaperRecord] = []
        try:
            lists = await self.openalex.reference_lists(seed_ids)
            result.requests += 1 + (len(seed_ids) - 1) // 50
        except SourceError as e:
            result.errors.append(f"citations / references: {e}")
            lists = {}
        cited_by: dict[str, list[str]] = {}
        for seed, refs in lists.items():
            for ref in dict.fromkeys(refs):
                cited_by.setdefault(ref, []).append(seed)
        counts = Counter({ref: len(s) for ref, s in cited_by.items()})
        new = [ref for ref, n in counts.most_common() if ref not in known and n >= self.min_references]
        new = new[:self.max_references]
        fetched: dict[str, PaperRecord] = {}
        if new:
            try:
                fetched = {r.openalex_id: r for r in await self.openalex.works(new)}
                result.requests += (len(new) + 49) // 50
            except SourceError as e:
                result.errors.append(f"citations / reference lookup: {e}")
        for ref, seeds_citing in cited_by.items():
            paper = known.get(ref) or fetched.get(ref)
            if paper is None:
                continue
            for seed in seeds_citing:
                records.append(paper.model_copy(update={"source": SOURCE, "found_by_query": BACKWARD + seed}))
        return records

    async def _forward(self, seed_ids: list[str], core: str | None, result: "SnowballResult") -> list[PaperRecord]:
        """Works citing the seeds, the core term ranking them (one request)."""
        if self.citing <= 0:
            return []
        try:
            citing = await self.openalex.citing(seed_ids, limit=self.citing, search=core)
            result.requests += 1
        except SourceError as e:
            result.errors.append(f"citations / citing: {e}")
            return []
        seed_set = set(seed_ids)
        return [record.model_copy(update={"source": SOURCE, "found_by_query": FORWARD + seed})
                for record, refs in citing for seed in seed_set & set(refs)]
