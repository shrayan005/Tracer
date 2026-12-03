"""
Full-text finder (step 4.2): WHERE might a legal free full text of this paper be?
It only finds links; downloading is step 4.3. Returns links best first:

  1. NCBI PMC XML     structured (JATS) from PubMed Central itself: the most reliable XML route (ncbi_pmc.py)
  1b. Europe PMC XML  the same archive mirrored; often down, so off by default (EUROPEPMC_FULLTEXT)
  2. arXiv PDF        if the paper has an arXiv id or an arXiv DOI (no request needed)
  3. metadata PDF     the pdf_url a search source already gave us (no request needed)
  4. OpenAlex copies  every open-access location OpenAlex lists (repositories, Europe PMC...): search results keep
                      only the primary one, often a publisher site that answers 403 (OPENALEX_FULLTEXT)
  5. Unpaywall PDFs   legal copies on publisher sites and university repositories
  6. CORE PDFs        repository full texts aggregated by core.ac.uk (only with CORE_API_KEY)
  7. landing pages    open-access pages without a PDF link, from Unpaywall and then OpenAlex's repository locations
                      (PubMed/PMC pages excluded): one extra request each, so last
Every link keeps its `via` name (ncbi_pmc, arxiv, metadata, openalex-location, unpaywall, core, unpaywall-landing,
openalex-landing):
FetchResult and its failures show which route worked.

The Europe PMC XML URL needs a PMC id. Two ways to get it, run at the same time:
  - ask Europe PMC (by PMID/DOI)            - often slow or down (measured: 5-33 s, timeouts)
  - spot it in an Unpaywall/metadata link   - free: ".../articles/PMC8174684/" names it
Every lookup has a time limit, and a failing source is skipped: fewer links, never a crash. The limit leaves room
for ONE retry (the clients retry a timeout / network error / HTTP 5xx once). A lookup that failed for a reason that
may pass makes the answer `incomplete`: the fetcher then never remembers the paper as "no free full text".
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

import httpx

from app.common.logging import get_logger
from app.common.tracing import slot, span
from app.domain.errors import SourceError
from app.domain.schemas import FoundLinks, FullTextLink, PaperRecord
from app.integrations.sources.openalex import OpenAccessCopies
from app.integrations.sources.unpaywall import UnpaywallResult

T = TypeVar("T")

log = get_logger(__name__)

EPMC_REST = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PMCID = re.compile(r"PMC\d{4,9}")
# arXiv's own DOIs: "10.48550/arxiv.2310.09478" (new ids) or "10.48550/arxiv.cs/0112017" (old ids). OpenAlex gives
# this DOI but no arXiv id, so an arXiv paper found there looked paywalled (measured 26 Nov 2026: MiniGPT-v2 in
# topic 702 was summarised from its abstract only).
ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})$", re.IGNORECASE)


def arxiv_id_from_doi(doi: str | None) -> str | None:
    """'10.48550/arXiv.2310.09478' -> '2310.09478'; None for any other DOI."""
    match = ARXIV_DOI.match((doi or "").strip())
    return match.group(1) if match else None


class PmcLookup(Protocol):                     # EuropePmcClient (or a fake in tests)
    async def find_pmcid(self, *, pmid: str | None = None, doi: str | None = None) -> str | None: ...


class OpenAccessLookup(Protocol):              # UnpaywallClient (or a fake in tests)
    async def lookup(self, doi: str) -> UnpaywallResult: ...


class NcbiLookup(PmcLookup, Protocol):        # NcbiPmcClient (or a fake in tests)
    def xml_url(self, pmcid: str) -> str: ...


class OpenAlexLookup(Protocol):               # OpenAlexClient (or a fake in tests)
    async def open_access_copies(self, *, openalex_id: str | None = None,
                                 doi: str | None = None) -> OpenAccessCopies: ...


class CoreLookup(Protocol):                   # CoreClient (or a fake in tests)
    async def pdf_urls(self, doi: str) -> list[str]: ...


class FullTextFinder:
    def __init__(self, europepmc: PmcLookup | None, unpaywall: OpenAccessLookup | None, *,
                 max_parallel: int = 10, lookup_timeout_s: float = 10.0, pmc_xml: bool = True,
                 ncbi: NcbiLookup | None = None, openalex: OpenAlexLookup | None = None,
                 core: CoreLookup | None = None):
        self.europepmc = europepmc
        self.pmc_xml = pmc_xml                      # False: never download XML from Europe PMC (PDFs only)
        self.unpaywall = unpaywall
        self.ncbi = ncbi                            # NCBI PubMed Central: the same archive, a more reliable service
        self.openalex = openalex                    # every open-access location of the work (one request)
        self.core = core                            # CORE repository full texts (only with a key)
        self.max_parallel = max_parallel            # papers looked up at the same time
        self.lookup_timeout_s = lookup_timeout_s    # per request, per source
        # per source, per paper: two tries of lookup_timeout_s plus the clients' pause before the retry (2 s)
        self.lookup_deadline_s = 2 * lookup_timeout_s + min(3.0, lookup_timeout_s)

    async def find_links(self, paper: PaperRecord) -> list[FullTextLink]:
        return (await self.find(paper)).links

    async def find(self, paper: PaperRecord) -> FoundLinks:
        """The links (best first) and which lookups failed. Never raises for a failing source."""
        problems: list[tuple[str, bool]] = []                     # (why, temporary?) per failed lookup
        pmcid, open_access, ncbi_pmcid, copies, core_pdfs = await asyncio.gather(
            self._europepmc(paper, problems), self._unpaywall(paper, problems), self._ncbi(paper, problems),
            self._openalex(paper, problems), self._core(paper, problems))
        pmcid = pmcid or open_access.pmcid or copies.pmcid or _pmcid_in(paper.pdf_url)

        links: list[FullTextLink] = []
        if self.ncbi is not None and (ncbi_pmcid or pmcid):     # any source's PMC id will do for NCBI
            links.append(FullTextLink(kind="xml", url=self.ncbi.xml_url(ncbi_pmcid or pmcid), via="ncbi_pmc"))
        if pmcid and self.pmc_xml:
            links.append(FullTextLink(kind="xml", url=f"{EPMC_REST}/{pmcid}/fullTextXML", via="europepmc"))
        arxiv_id = paper.arxiv_id or arxiv_id_from_doi(paper.doi)
        if arxiv_id:
            links.append(FullTextLink(kind="pdf", url=f"https://arxiv.org/pdf/{arxiv_id}", via="arxiv"))
        if paper.pdf_url:
            links.append(FullTextLink(kind="pdf", url=paper.pdf_url, via="metadata"))
        links += [FullTextLink(kind="pdf", url=url, via="openalex-location", license=license)
                  for url, license in copies.pdfs]
        links += [FullTextLink(kind="pdf", url=url, via="unpaywall", license=license)
                  for url, license in open_access.pdfs]
        links += [FullTextLink(kind="pdf", url=url, via="core") for url in core_pdfs]
        links += [FullTextLink(kind="landing", url=url, via="unpaywall-landing")       # last: one extra request each
                  for url in open_access.landings]
        links += [FullTextLink(kind="landing", url=url, via="openalex-landing") for url in copies.landings]
        return FoundLinks(links=_dedupe(links), lookup_failures=sorted(why for why, _ in problems),
                          incomplete=any(temporary for _, temporary in problems))

    async def find_many(self, papers: dict[int, PaperRecord]) -> dict[int, list[FullTextLink]]:
        """find_links for several papers at once ({key: paper} -> {key: links})."""
        semaphore = asyncio.Semaphore(self.max_parallel)

        async def one(key: int, paper: PaperRecord) -> tuple[int, list[FullTextLink]]:
            async with slot(semaphore, "lookup slot"):
                with span(f"find full text {key}", paper=key):
                    return key, await self.find_links(paper)

        return dict(await asyncio.gather(*(one(k, p) for k, p in papers.items())))

    async def _europepmc(self, paper: PaperRecord, problems: list) -> str | None:
        if self.europepmc is None or not (paper.pmid or paper.doi):
            return None
        return await self._lookup("europepmc", paper, problems, None,
                                  lambda: self.europepmc.find_pmcid(pmid=paper.pmid, doi=paper.doi))

    async def _ncbi(self, paper: PaperRecord, problems: list) -> str | None:
        if self.ncbi is None or not (paper.pmid or paper.doi):
            return None
        return await self._lookup("ncbi_pmc", paper, problems, None,
                                  lambda: self.ncbi.find_pmcid(pmid=paper.pmid, doi=paper.doi))

    async def _unpaywall(self, paper: PaperRecord, problems: list) -> UnpaywallResult:
        if self.unpaywall is None or not paper.doi:
            return UnpaywallResult()
        return await self._lookup("unpaywall", paper, problems, UnpaywallResult(),
                                  lambda: self.unpaywall.lookup(paper.doi))

    async def _openalex(self, paper: PaperRecord, problems: list) -> OpenAccessCopies:
        if self.openalex is None or not (paper.openalex_id or paper.doi):
            return OpenAccessCopies()
        return await self._lookup("openalex", paper, problems, OpenAccessCopies(),
                                  lambda: self.openalex.open_access_copies(openalex_id=paper.openalex_id,
                                                                           doi=paper.doi))

    async def _core(self, paper: PaperRecord, problems: list) -> list[str]:
        if self.core is None or not paper.doi:
            return []
        return await self._lookup("core", paper, problems, [], lambda: self.core.pdf_urls(paper.doi))

    async def _lookup(self, source: str, paper: PaperRecord, problems: list, empty: T,
                      call: Callable[[], Awaitable[T]]) -> T:
        """call() under the deadline. Any failure means `empty` (fewer links, never a failed run), noted in
        `problems` with whether it may pass (then the paper must not be remembered as a miss)."""
        try:
            return await asyncio.wait_for(call(), timeout=self.lookup_deadline_s)
        except Exception as e:                  # noqa: BLE001 (SourceError, timeout, a parse bug: never fail the run)
            why = _why(e, self.lookup_deadline_s)
            log.warning("full-text lookup skipped (%s) for %r: %s", source, paper.title[:60], why)
            problems.append((f"{source} lookup: {why}", is_temporary(e)))
            return empty


def is_temporary(error: Exception) -> bool:
    """Could the same lookup work in a minute? Timeouts, network errors, HTTP 5xx/429 and a garbled answer
    (an HTML error page with HTTP 200) may pass; an HTTP 4xx answer or a bug in our parsing will not."""
    if isinstance(error, (TimeoutError, httpx.HTTPError)):
        return True
    if isinstance(error, SourceError):
        return error.retryable or error.status is None
    return False


def _why(error: Exception, timeout_s: float) -> str:
    if isinstance(error, TimeoutError):
        return f"timed out after {timeout_s:.0f}s"          # "timed out": a temporary failure for the miss cache
    if isinstance(error, SourceError):
        return str(error).removeprefix(f"[{error.source}] ")
    return f"{type(error).__name__}: {error}"


def _pmcid_in(url: str | None) -> str | None:
    match = PMCID.search(url or "")
    return match.group(0) if match else None


def _dedupe(links: list[FullTextLink]) -> list[FullTextLink]:
    """Drop repeated URLs (ignoring http/https, case and a trailing slash); keep the first = best."""
    seen: set[str] = set()
    unique = []
    for link in links:
        key = link.url.strip().rstrip("/").lower().replace("http://", "https://")
        if key not in seen:
            seen.add(key)
            unique.append(link)
    return unique
