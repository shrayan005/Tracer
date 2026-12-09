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
    similar    PubMed's "similar articles" of the seeds that have a PMID (one elink request, then one efetch for
               the new ones): the papers most seeds list first. PubMed compares title, abstract and MeSH terms, so
               it finds studies worded differently from every query ("intermittent energy restriction" for a
               fasting topic). Free check of 3 Dec 2026 on the 56 dev-case gold papers the search missed: top 50
               per seed held 24 of them, top 100 by votes 14 (fasting 8 of 20); OpenAlex related_works held 6.
               OFF by default (config.py SNOWBALL_SIMILAR): more gold found, but fewer kept by the prefilter.

Every (seed, paper) link becomes one record with source "citations", so after merging a paper's found_by
holds one entry per seed pointing to it; the prefilter counts them ("pointed to by N seeds").
Measured on the 6 dev search-recall cases (30 Nov 2026, same stored queries, keep 60; config.py SNOWBALL_*):
found recall 0.37 -> 0.60, kept by the prefilter 0.32 -> 0.49, for 5 more OpenAlex requests and ~3-4 s a run.
Seeds reviews-first beat best-match-first (found 0.60 vs 0.54 with 4 reviews at most, 0.52 with none).
"""

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field

from app.common.logging import get_logger
from app.domain.errors import SourceError
from app.domain.schemas import Candidate, PaperRecord
from app.integrations.sources.pubmed import to_record as pubmed_record
from app.services.dedupe import record_keys
from app.services.prefilter import STOPWORDS, keywords, prefilter

log = get_logger(__name__)

# Words about a study's design or wording, not about WHAT was studied: never the core term.
GENERIC_WORDS = STOPWORDS | {
    "randomized", "randomised", "controlled", "trial", "trials", "double", "blind", "blinded", "placebo",
    "systematic", "meta", "narrative", "reviews", "studies", "pilot", "preliminary", "evidence", "update",
    "effects", "impact", "influence", "role", "improves", "improve", "improved", "enhances", "enhance",
    "increases", "increase", "reduces", "reduce", "does", "not", "can", "may", "versus", "between",
    "after", "following", "from", "into", "its", "their", "new", "novel", "potential", "possible", "use",
    "changes", "response", "responses", "associated", "association", "relationship", "comparison",
    "comparative", "different", "current", "future", "applications", "benefits", "insights", "importance",
    "without", "combined", "combination", "plus", "alone", "via", "toward", "towards", "what", "how", "why",
}


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def core_term(queries: list[str]) -> str | None:
    """The word most queries share (e.g. 'creatine'): seeds must name it, and it ranks the citing works."""
    counts = Counter(w for q in queries for w in keywords([q]) if w not in GENERIC_WORDS and not w.isdigit())
    if not counts:
        return None
    first = {w: i for i, w in reversed(list(enumerate(w for q in queries for w in tokens(q))))}
    return min(counts, key=lambda w: (-counts[w], first.get(w, 0)))   # ties: the word named first


SOURCE = "citations"
SIMILAR_SOURCE = "similar"        # found_by source of a similar-articles link (prefilter.SEED_SOURCES counts both)
SIMILAR = "similar to "           # found_by query of a similar link: "similar to W123"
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
                 min_references: int = 1, citing: int = 50, pubmed=None, similar: int = 0,
                 similar_per_seed: int = 50):
        self.openalex = openalex
        self.seeds = seeds                       # seed papers at most
        self.seed_reviews = seed_reviews         # of which reviews at most (picked first)
        self.max_references = max_references     # new referenced works looked up at most (most-cited first)
        self.min_references = min_references     # ...and only those cited by at least this many seeds
        self.citing = citing                     # citing works requested (one request; 0 = no forward step)
        self.pubmed = pubmed                     # PubMedClient for the similar step (None = no similar step)
        self.similar = similar                   # new similar articles added at most (0 = no similar step)
        self.similar_per_seed = similar_per_seed  # PubMed's similar list read per seed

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
        backward, forward, similar = await asyncio.gather(self._backward(seed_ids, known, result),
                                                          self._forward(seed_ids, core, result),
                                                          self._similar(seeds, candidates, result))
        result.records = backward + forward + similar
        result.records = [r for r in result.records if not excluded & set(record_keys(r))] if excluded \
            else result.records
        known_keys = {k for c in candidates for k in record_keys(c.paper)}
        result.new_papers = len({record_keys(r)[0] for r in result.records
                                 if record_keys(r) and not known_keys & set(record_keys(r))})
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

    async def _similar(self, seeds: list[Candidate], candidates: list[Candidate],
                       result: "SnowballResult") -> list[PaperRecord]:
        """PubMed's similar articles of the seeds: known papers get a link per seed listing them; of the new ones
        the `similar` most listed (then best placed) are fetched (one efetch) and linked the same way."""
        if self.pubmed is None or self.similar <= 0:
            return []
        seed_of = {s.paper.pmid: s.paper.openalex_id or s.paper.pmid for s in seeds if s.paper.pmid}
        if not seed_of:
            return []                            # no seed in PubMed (e.g. a computer-science topic)
        try:
            lists = await self.pubmed.similar(list(seed_of), self.similar_per_seed)
            result.requests += 1
        except SourceError as e:
            result.errors.append(f"citations / similar: {e}")
            return []
        known = {c.paper.pmid: c.paper for c in candidates if c.paper.pmid}
        listed_by: dict[str, list[str]] = {}
        best_place: dict[str, int] = {}
        for seed_pmid, similar in lists.items():
            for place, pmid in enumerate(similar):
                if pmid in seed_of:
                    continue
                listed_by.setdefault(pmid, []).append(seed_of.get(seed_pmid, seed_pmid))
                best_place[pmid] = min(best_place.get(pmid, place), place)
        new = sorted((p for p in listed_by if p not in known), key=lambda p: (-len(listed_by[p]), best_place[p]))
        fetched: dict[str, PaperRecord] = {}
        if new[:self.similar]:
            try:
                entries = await self.pubmed.fetch(new[:self.similar])
                result.requests += 1
                fetched = {p: r for p, e in entries.items() if (r := pubmed_record(e, "")) is not None}
            except SourceError as e:
                result.errors.append(f"citations / similar lookup: {e}")
        records = []
        for pmid, by in listed_by.items():
            paper = known.get(pmid) or fetched.get(pmid)
            if paper is None:
                continue
            records += [paper.model_copy(update={"source": SIMILAR_SOURCE, "found_by_query": SIMILAR + seed})
                        for seed in dict.fromkeys(by)]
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
