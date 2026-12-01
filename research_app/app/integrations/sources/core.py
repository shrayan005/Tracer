"""
CORE (core.ac.uk): an aggregator of open-access full texts harvested from thousands of repositories (university
repositories, preprint servers, ...). Used only to find LEGAL free copies of a paper by its DOI (step 4.2).

API v3, a free key is needed (register at https://core.ac.uk/services/api): without CORE_API_KEY it is skipped,
like Unpaywall without an email. Docs: https://api.core.ac.uk/docs/v3
    GET https://api.core.ac.uk/v3/search/works/?q=doi:"10.1371/journal.pone.0000308"&limit=2
    header  Authorization: Bearer <key>
Limits (docs, 1 Dec 2026): registered personal users 1,000 tokens a day, at most 25 a minute; a simple search
costs 1 token. Over the limit CORE answers HTTP 429: a temporary failure (fewer links, never cached as a miss).

Response shape, checked with one real (keyless) request on 1 Dec 2026, which differs from the published schema:
camelCase keys (`downloadUrl`, `sourceFulltextUrls`, `totalHits`, not the documented snake_case), and `links` is a
list of objects {"type": "download" | "reader" | "display" | "thumbnail_m" ..., "url": ...}, not of strings.
The parser accepts both spellings and both link shapes.

Downloads follow CORE's PDF download policy (docs, "PDF download policy"): the work's `downloadUrl` first (their
preferred route); "where users are prevented, restricted or blocked from reaching" it, API users may download the
same file from GET https://api.core.ac.uk/v3/outputs/{id}/download with their key (costs API tokens). Live on 1 Dec
2026 core.ac.uk/download/... answered our polite User-Agent with a Cloudflare challenge (HTTP 403), so the API route
is added right after it; the downloader sends the key ONLY to api.core.ac.uk (SafeDownloader host_headers).
Harvesting CORE's file servers around the API is explicitly not allowed by CORE, and not done here.
"""

import re

import httpx

from app.integrations.sources.base import http_get, normalize_doi
from app.integrations.sources.ncbi_pmc import json_object

SEARCH_URL = "https://api.core.ac.uk/v3/search/works/"   # trailing slash: without it CORE answers 301 first
API_HOST = "api.core.ac.uk"
API_DOWNLOAD = "https://api.core.ac.uk/v3/outputs/{}/download"
CORE_FILE = re.compile(r"^https?://core\.ac\.uk/download/(?:pdf/)?(\d+)\.pdf$")   # CORE's copy of output {id}
MAX_LINKS = 3                                            # per paper: each failing link costs a download attempt


def auth_headers(api_key: str) -> dict[str, dict[str, str]]:
    """For SafeDownloader(host_headers=...): the key goes to CORE's API host only, never to any other site."""
    return {API_HOST: {"Authorization": f"Bearer {api_key}"}}


class CoreClient:
    name = "core"

    def __init__(self, client: httpx.AsyncClient, api_key: str, timeout: float = 30):
        self.client = client          # the SHARED async HTTP client
        self.api_key = api_key
        self.timeout = timeout

    async def pdf_urls(self, doi: str) -> list[str]:
        """Full-text download links CORE knows for this DOI, best first ([] if CORE has no copy)."""
        response = await http_get(self.client, self.name, SEARCH_URL, timeout=self.timeout, retries=1,
                                  params={"q": f'doi:"{doi}"', "limit": 3},
                                  headers={"Authorization": f"Bearer {self.api_key}"})
        return parse(json_object(response, self.name), doi)


def parse(data: dict, doi: str) -> list[str]:
    """CORE search JSON -> download URLs of the works whose DOI is exactly this one (pure function: easy to test).
    Order: the work's downloadUrl (CORE's own cached copy), the same file through the API download endpoint (see
    the module docstring), its other "download" links, then its source full-text URLs."""
    wanted = normalize_doi(doi)
    results = data.get("results")
    urls: list[str] = []
    for work in results if isinstance(results, list) else []:
        if not isinstance(work, dict) or normalize_doi(_text(work.get("doi"))) != wanted:
            continue                                  # a search can also match other works: only the exact DOI
        candidates = [work.get("downloadUrl"), work.get("download_url")]
        for link in work.get("links") or []:
            if isinstance(link, dict) and link.get("type") == "download":
                candidates.append(link.get("url"))
        candidates += list(work.get("sourceFulltextUrls") or work.get("source_fulltext_urls") or [])
        for url in candidates:
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            via_api = API_DOWNLOAD.format(match.group(1)) if (match := CORE_FILE.match(url)) else None
            for link in (url, via_api):
                if link and link not in urls:
                    urls.append(link)
    return urls[:MAX_LINKS]


def _text(value) -> str | None:
    return value if isinstance(value, str) else None
