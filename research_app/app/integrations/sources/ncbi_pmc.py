"""
NCBI PubMed Central (PMC): free full texts of biomedical papers, run by the US National Library of Medicine.
Funders (NIH, Wellcome ...) require deposits here, so even papers from paywalled journals often have a free copy.

Two public services, no key needed:
    ID converter  DOI or PMID -> PMC id      https://pmc.ncbi.nlm.nih.gov/tools/idconv/
    E-utilities   PMC id -> the article as JATS XML (efetch db=pmc), the format jats.py already reads

Why next to Europe PMC (which mirrors the same archive): measured 26 Nov 2026 on topic 2259, Europe PMC gave 1 of
3 PMC papers (one HTTP 500, one timeout); NCBI gave all 3 with their full body.
NCBI allows 3 requests a second without a key, so lookups are spaced out (see _throttle).
"""

import asyncio
import re
import time

import httpx

from app.domain.errors import SourceError
from app.integrations.sources.base import http_get

IDCONV_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
TOOL = "research_app"                 # NCBI asks callers to name their tool (no contact details are sent)
MIN_INTERVAL_S = 0.34                 # 3 requests a second at most
MIN_INTERVAL_WITH_KEY_S = 0.11        # 10 a second with an NCBI API key (NCBI_API_KEY)
PMCID = re.compile(r"PMC(\d+)")


class NcbiRateLimit:
    """Spaces NCBI requests out. ONE instance is shared by every NCBI client of the process (dependencies.py):
    NCBI counts requests per caller, not per endpoint (idconv, efetch db=pmc and efetch db=pubmed together)."""

    def __init__(self, min_interval_s: float = MIN_INTERVAL_S):
        self.min_interval_s = min_interval_s
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            wait = self._last + self.min_interval_s - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


class NcbiPmcClient:
    name = "ncbi_pmc"

    def __init__(self, client: httpx.AsyncClient, timeout: float = 30, limiter: NcbiRateLimit | None = None):
        self.client = client                     # the SHARED async HTTP client
        self.timeout = timeout
        self.limiter = limiter or NcbiRateLimit()

    async def find_pmcid(self, *, pmid: str | None = None, doi: str | None = None) -> str | None:
        """'PMC8893218' if PubMed Central has this paper, else None. The PMID is tried first (exact), then the DOI."""
        ident = pmid if pmid and pmid.isdigit() else doi
        if not ident:
            return None
        await self._throttle()
        response = await http_get(self.client, self.name, IDCONV_URL, timeout=self.timeout, retries=1,
                                  params={"ids": ident, "format": "json", "tool": TOOL})
        records = json_object(response, self.name).get("records") or []
        first = records[0] if isinstance(records, list) and records else {}
        pmcid = str(first.get("pmcid") or "") if isinstance(first, dict) else ""
        return pmcid if PMCID.fullmatch(pmcid) else None

    @staticmethod
    def xml_url(pmcid: str) -> str:
        """Where the article's JATS XML is (downloaded by the normal downloader, with its safety checks)."""
        return f"{EFETCH_URL}?db=pmc&id={PMCID.fullmatch(pmcid).group(1)}&retmode=xml&tool={TOOL}"

    async def _throttle(self) -> None:
        """Space requests out (the finder looks up ~10 papers at once; NCBI answers 429 above 3/s)."""
        await self.limiter.wait()


def json_object(response: httpx.Response, source: str) -> dict:
    """The response's JSON object, or SourceError: a service sometimes answers 200 with an HTML error page,
    and a raw JSONDecodeError would escape the finder and fail the whole research job."""
    try:
        data = response.json()
    except ValueError as e:                      # json.JSONDecodeError (and bad encodings) are ValueErrors
        raise SourceError(source, f"not JSON ({response.headers.get('content-type', 'no content type')})") from e
    if not isinstance(data, dict):
        raise SourceError(source, f"unexpected JSON ({type(data).__name__}, not an object)")
    return data
