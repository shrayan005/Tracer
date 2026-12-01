"""
Full-text finder (step 4.2): WHERE might a legal free full text of this paper be?
It only finds links; downloading is step 4.3. Returns links best first:

  1. NCBI PMC XML     structured (JATS) from PubMed Central itself: the most reliable XML route (ncbi_pmc.py)
  1b. Europe PMC XML  the same archive mirrored; often down, so off by default (EUROPEPMC_FULLTEXT)
  2. arXiv PDF        if the paper has an arXiv id or an arXiv DOI (no request needed)
  3. metadata PDF     the pdf_url a search source already gave us (no request needed)
  4. Unpaywall PDFs   legal copies on publisher sites and university repositories

The Europe PMC XML URL needs a PMC id. Two ways to get it, run at the same time:
  - ask Europe PMC (by PMID/DOI)            - often slow or down (measured: 5-33 s, timeouts)
  - spot it in an Unpaywall/metadata link   - free: ".../articles/PMC8174684/" names it
Every lookup has a time limit, and a failing source is skipped: fewer links, never a crash.
"""

import asyncio
import re
from typing import Protocol

from app.common.logging import get_logger
from app.common.tracing import slot, span
from app.domain.errors import SourceError
from app.domain.schemas import FullTextLink, PaperRecord
from app.integrations.sources.unpaywall import UnpaywallResult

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


class FullTextFinder:
    def __init__(self, europepmc: PmcLookup | None, unpaywall: OpenAccessLookup | None, *,
                 max_parallel: int = 10, lookup_timeout_s: float = 10.0, pmc_xml: bool = True,
                 ncbi: NcbiLookup | None = None):
        self.europepmc = europepmc
        self.pmc_xml = pmc_xml                      # False: never download XML from Europe PMC (PDFs only)
        self.unpaywall = unpaywall
        self.ncbi = ncbi                            # NCBI PubMed Central: the same archive, a more reliable service
        self.max_parallel = max_parallel            # papers looked up at the same time
        self.lookup_timeout_s = lookup_timeout_s    # per source, per paper

    async def find_links(self, paper: PaperRecord) -> list[FullTextLink]:
        pmcid, open_access, ncbi_pmcid = await asyncio.gather(
            self._europepmc(paper), self._unpaywall(paper), self._ncbi(paper))
        pmcid = pmcid or open_access.pmcid or _pmcid_in(paper.pdf_url)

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
        links += [FullTextLink(kind="pdf", url=url, via="unpaywall", license=license)
                  for url, license in open_access.pdfs]
        links += [FullTextLink(kind="landing", url=url, via="unpaywall-landing")       # last: one extra request each
                  for url in open_access.landings]
        return _dedupe(links)

    async def find_many(self, papers: dict[int, PaperRecord]) -> dict[int, list[FullTextLink]]:
        """find_links for several papers at once ({key: paper} -> {key: links})."""
        semaphore = asyncio.Semaphore(self.max_parallel)

        async def one(key: int, paper: PaperRecord) -> tuple[int, list[FullTextLink]]:
            async with slot(semaphore, "lookup slot"):
                with span(f"find full text {key}", paper=key):
                    return key, await self.find_links(paper)

        return dict(await asyncio.gather(*(one(k, p) for k, p in papers.items())))

    async def _europepmc(self, paper: PaperRecord) -> str | None:
        if self.europepmc is None or not (paper.pmid or paper.doi):
            return None
        try:
            return await asyncio.wait_for(self.europepmc.find_pmcid(pmid=paper.pmid, doi=paper.doi),
                                          timeout=self.lookup_timeout_s)
        except Exception as e:                  # noqa: BLE001 (SourceError, timeout, a parse bug: never fail the run)
            log.warning("full-text lookup skipped (europepmc) for %r: %s", paper.title[:60],
                        _why(e, self.lookup_timeout_s))
            return None

    async def _ncbi(self, paper: PaperRecord) -> str | None:
        if self.ncbi is None or not (paper.pmid or paper.doi):
            return None
        try:
            return await asyncio.wait_for(self.ncbi.find_pmcid(pmid=paper.pmid, doi=paper.doi),
                                          timeout=self.lookup_timeout_s)
        except Exception as e:                  # noqa: BLE001 (SourceError, timeout, a parse bug: never fail the run)
            log.warning("full-text lookup skipped (ncbi_pmc) for %r: %s", paper.title[:60],
                        _why(e, self.lookup_timeout_s))
            return None

    async def _unpaywall(self, paper: PaperRecord) -> UnpaywallResult:
        if self.unpaywall is None or not paper.doi:
            return UnpaywallResult()
        try:
            return await asyncio.wait_for(self.unpaywall.lookup(paper.doi), timeout=self.lookup_timeout_s)
        except Exception as e:                  # noqa: BLE001 (SourceError, timeout, a parse bug: never fail the run)
            log.warning("full-text lookup skipped (unpaywall) for %r: %s", paper.title[:60],
                        _why(e, self.lookup_timeout_s))
            return UnpaywallResult()


def _why(error: Exception, timeout_s: float) -> str:
    if isinstance(error, TimeoutError):
        return f"no answer in {timeout_s:.0f}s"
    return str(error) if isinstance(error, SourceError) else f"{type(error).__name__}: {error}"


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
