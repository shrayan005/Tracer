"""
Missing abstracts from PubMed (30 Nov 2026): runs after the prefilter, before screening.

    1. kept papers without a usable abstract (none, or shorter than min_chars)
    2. stored by an earlier run? (the papers table keeps what PubMed gave before) -> use it, no request
    3. no PMID but a DOI -> esearch "<doi>"[doi] (batched) to find one
    4. efetch the PMIDs (200 per request) -> abstract + publication types ("Randomized Controlled Trial" ...)
    5. store them on the paper (the papers table is shared: other topics reuse them), and remember the misses
       ("PubMed has no abstract for this PMID", "this DOI is not in PubMed") so they are not asked again every run

The publication types go into the paper's pub_types, where study_type.official_type() already reads them: an RCT
tagged by PubMed is labelled randomized_trial by code (screening's embedding gate, reconcile), not by an LLM guess.

    6. still missing, with a DOI -> a second source (Semantic Scholar's batch lookup: one request for all of them),
       misses remembered per DOI the same way (9 Dec 2026)

Why the second source (9 Dec 2026, Docker topic 8, remittances in Nepal): "10 of 60 papers had no abstract: 0 filled
in (0 from PubMed)" -- economics papers are not in PubMed, and OpenAlex drops Elsevier abstracts for licensing. One
of them (World Development 2018, 10.1016/j.worlddev.2018.05.019) was then selected at rank 8 with nothing to read.
OpenAlex and PubMed had no abstract for it; Semantic Scholar's batch lookup did (checked by hand the same day).

Never fatal: a timeout, a 429, bad XML or a database error is logged, and the papers simply stay as they were.
"""

from dataclasses import dataclass, field
from typing import Protocol

from app.common.logging import get_logger
from app.domain.errors import SourceError
from app.domain.schemas import PaperRecord
from app.integrations.miss_cache import MissCache
from app.integrations.sources.base import normalize_doi
from app.integrations.sources.pubmed import PubMedClient, PubMedEntry
from app.repositories.paper_repository import PaperRepository
from app.repositories.session import UnitOfWork

log = get_logger(__name__)

NO_ABSTRACT_KEY = "pubmed:noabstract:{paper_id}"     # per PMID
NO_PMID_KEY = "pubmed:nopmid:{paper_id}"             # per DOI
NO_EXTRA_KEY = "{source}:noabstract:{{paper_id}}"     # per DOI, per second source (e.g. semantic_scholar)


class AbstractSource(Protocol):
    """A second source of abstracts by DOI (SemanticScholarClient.abstracts, or a fake in tests)."""
    name: str

    async def abstracts(self, dois: list[str]) -> dict[str, str | None]: ...


@dataclass
class AbstractFill:
    """What one fill did (the pipeline puts it in run_stats, the evals print it)."""
    missing: int = 0             # papers without a usable abstract
    from_db: int = 0             # ...that an earlier run had already stored
    with_pmid: int = 0           # ...that have a PMID (after the DOI lookup)
    pmid_from_doi: int = 0       # PMIDs found by DOI
    fetched: int = 0             # abstracts PubMed gave now
    skipped_known_misses: int = 0
    tagged: int = 0              # papers that got new publication types
    requests: int = 0            # NCBI requests sent
    extra_source: str = ""       # the second source's name ("" when there is none)
    fetched_extra: int = 0       # abstracts the second source gave now
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.missing} without an abstract: {self.from_db} stored earlier, {self.fetched} from PubMed "
                f"({self.with_pmid} with a PMID, {self.pmid_from_doi} found by DOI, {self.skipped_known_misses} "
                f"known misses skipped), {self.tagged} got publication types, {self.requests} NCBI requests"
                + (f", {self.fetched_extra} from {self.extra_source}" if self.extra_source else "")
                + (f", errors: {'; '.join(self.errors)}" if self.errors else ""))


class AbstractFiller:
    def __init__(self, pubmed: PubMedClient, unit_of_work: UnitOfWork | None = None, *,
                 no_abstract: MissCache | None = None, no_pmid: MissCache | None = None,
                 min_chars: int = 200, doi_lookup: bool = True, doi_lookup_max: int = 60,
                 extra: AbstractSource | None = None, no_extra: MissCache | None = None):
        self.pubmed = pubmed
        self.unit_of_work = unit_of_work        # None: nothing read from or stored in the database (evals)
        self.no_abstract = no_abstract          # misses remembered per PMID (None: always ask)
        self.no_pmid = no_pmid                  # misses remembered per DOI
        self.min_chars = min_chars
        self.doi_lookup = doi_lookup
        self.doi_lookup_max = doi_lookup_max
        self.extra = extra                      # second source by DOI, asked after PubMed (None: PubMed only)
        self.no_extra = no_extra                # its misses, remembered per DOI

    def needs_abstract(self, paper: PaperRecord) -> bool:
        return len((paper.abstract or "").strip()) < self.min_chars

    async def fill(self, papers: list[PaperRecord], paper_ids: list[int] | None = None) -> AbstractFill:
        """Fill in missing abstracts IN PLACE (the same PaperRecord objects screening gets). Never raises."""
        stats = AbstractFill(extra_source=self.extra.name if self.extra is not None else "")
        before = self.pubmed.requests
        try:
            await self._fill(papers, paper_ids, stats)
        except Exception as e:        # noqa: BLE001 - an optional enrichment must never fail a research run
            log.warning("PubMed abstracts skipped: %s", e, exc_info=not isinstance(e, SourceError))
            stats.errors.append(str(e)[:200])
        stats.requests = self.pubmed.requests - before
        if self.extra is not None and stats.missing:     # whatever PubMed did (or failed to do)
            try:
                await self._from_extra(papers, paper_ids, stats)
            except Exception as e:    # noqa: BLE001 - same: never fail a research run
                log.warning("%s abstracts skipped: %s", self.extra.name, e, exc_info=not isinstance(e, SourceError))
                error = str(e)[:200]                       # a SourceError already names its source
                stats.errors.append(error if isinstance(e, SourceError) else f"{self.extra.name}: {error}")
        if stats.missing:
            log.info("Missing abstracts: %s", stats.summary())
        return stats

    async def _from_extra(self, papers: list[PaperRecord], paper_ids: list[int] | None, stats: AbstractFill) -> None:
        """Papers still without a usable abstract after PubMed, by DOI, from the second source (one batch)."""
        by_doi: dict[str, list[int]] = {}
        for i, paper in enumerate(papers):
            doi = normalize_doi(paper.doi)
            if not doi or not self.needs_abstract(paper):
                continue
            if self.no_extra is not None and await self.no_extra.get(doi):
                continue
            by_doi.setdefault(doi, []).append(i)
        if not by_doi:
            return
        found = await self.extra.abstracts(list(by_doi))      # a SourceError (429, timeout): nothing remembered
        changed: list[int] = []
        for doi, indexes in by_doi.items():
            abstract = (found.get(doi) or "").strip()
            if not abstract and self.no_extra is not None:
                await self.no_extra.remember(doi, "no abstract" if doi in found else "not found")
            for i in indexes:
                if abstract and len(abstract) > len((papers[i].abstract or "").strip()):
                    papers[i].abstract = abstract
                    stats.fetched_extra += 1
                    changed.append(i)
        if paper_ids is not None and self.unit_of_work is not None and changed:
            await self._store(papers, paper_ids, changed)

    async def _fill(self, papers: list[PaperRecord], paper_ids: list[int] | None, stats: AbstractFill) -> None:
        need = [i for i, p in enumerate(papers) if self.needs_abstract(p)]
        stats.missing = len(need)
        if not need:
            return
        if paper_ids is not None and self.unit_of_work is not None:
            need = await self._from_db(papers, paper_ids, need, stats)

        prefetched: dict[str, PubMedEntry] = {}         # efetched while mapping DOIs to PMIDs: not asked twice
        if self.doi_lookup:
            prefetched = await self._pmids_by_doi(
                papers, [i for i in need if not papers[i].pmid and papers[i].doi], stats)
        asked: dict[str, list[int]] = {}
        for i in need:
            pmid = papers[i].pmid
            if pmid and pmid.isdigit():
                if self.no_abstract is not None and await self.no_abstract.get(pmid):
                    stats.skipped_known_misses += 1
                    continue
                asked.setdefault(pmid, []).append(i)
        stats.with_pmid = len(asked) + stats.skipped_known_misses
        if not asked:
            return
        entries = {pmid: prefetched[pmid] for pmid in asked if pmid in prefetched}
        try:
            entries.update(await self.pubmed.fetch([pmid for pmid in asked if pmid not in entries]))
        except SourceError as e:
            log.warning("PubMed efetch failed, screening without those abstracts: %s", e)
            stats.errors.append(str(e)[:200])
            if not entries:
                return
            asked = {pmid: ix for pmid, ix in asked.items() if pmid in entries}   # don't remember them as misses

        changed: list[int] = []
        for pmid, indexes in asked.items():
            entry = entries.get(pmid)
            if entry is None or not entry.abstract:
                if self.no_abstract is not None:
                    await self.no_abstract.remember(pmid, "not in PubMed" if entry is None else "no abstract")
            for i in indexes:
                if entry is not None and self._apply(papers[i], entry, stats):
                    changed.append(i)
        if paper_ids is not None and self.unit_of_work is not None and changed:
            await self._store(papers, paper_ids, changed)

    def _apply(self, paper: PaperRecord, entry: PubMedEntry, stats: AbstractFill) -> bool:
        changed = False
        if entry.abstract and len(entry.abstract) > len((paper.abstract or "").strip()):
            paper.abstract, changed = entry.abstract, True
            stats.fetched += 1
        new_tags = [t for t in entry.pub_types if t not in paper.pub_types]
        if new_tags:
            paper.pub_types, changed = paper.pub_types + new_tags, True
            stats.tagged += 1
        return changed

    async def _from_db(self, papers: list[PaperRecord], paper_ids: list[int], need: list[int],
                       stats: AbstractFill) -> list[int]:
        """Abstracts (and tags, PMIDs) an earlier run stored. Returns the papers still without one."""
        still = []
        async with self.unit_of_work() as session:
            repo = PaperRepository(session)
            for i in need:
                stored = await repo.get(paper_ids[i])
                if stored is None:
                    still.append(i)
                    continue
                paper = papers[i]
                paper.pmid = paper.pmid or stored.pmid
                paper.pub_types = paper.pub_types + [t for t in (stored.pub_types or []) if t not in paper.pub_types]
                if len((stored.abstract or "").strip()) > len((paper.abstract or "").strip()):
                    paper.abstract = stored.abstract
                if self.needs_abstract(paper):
                    still.append(i)
                else:
                    stats.from_db += 1
        return still

    async def _pmids_by_doi(self, papers: list[PaperRecord], indexes: list[int],
                            stats: AbstractFill) -> dict[str, PubMedEntry]:
        """Give papers without a PMID the one PubMed has for their DOI (esearch gives bare PMIDs; efetch maps them
        back by the DOI in each record). Returns those efetched entries: they already hold the abstracts."""
        by_doi: dict[str, list[int]] = {}
        for i in indexes:
            doi = normalize_doi(papers[i].doi)
            if not doi:
                continue
            if self.no_pmid is not None and await self.no_pmid.get(doi):
                continue
            by_doi.setdefault(doi, []).append(i)
        dois = list(by_doi)[:self.doi_lookup_max]
        if not dois:
            return {}
        try:
            pmids = await self.pubmed.pmids_for_dois(dois)
            entries = await self.pubmed.fetch(pmids) if pmids else {}
        except SourceError as e:
            log.warning("PubMed DOI lookup failed: %s", e)
            stats.errors.append(str(e)[:200])
            return {}
        found: set[str] = set()
        if entries:
            for entry in entries.values():
                if entry.doi in by_doi and entry.doi not in found:
                    found.add(entry.doi)
                    for i in by_doi[entry.doi]:
                        papers[i].pmid = entry.pmid
                        stats.pmid_from_doi += 1
        if self.no_pmid is not None:
            for doi in dois:
                if doi not in found:
                    await self.no_pmid.remember(doi, "no PubMed record for this DOI")
        return entries

    async def _store(self, papers: list[PaperRecord], paper_ids: list[int], changed: list[int]) -> None:
        """Save on the shared paper rows. A database error loses only this saving, not the run."""
        async with self.unit_of_work() as session:
            repo = PaperRepository(session)
            for i in changed:
                await repo.fill_abstract(paper_ids[i], abstract=papers[i].abstract, pub_types=papers[i].pub_types,
                                         pmid=papers[i].pmid)
