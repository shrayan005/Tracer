"""Rate limits for the academic sources (10 Dec 2026): ONE hook on the shared HTTP client, by host.

Every source client (and the downloader, for NCBI's XML) sends through get_http_client(), so limiting there
covers every caller at once (search, abstracts, full texts, ideas, snowball), with no limiter code in the
clients. Hosts not listed (publishers' PDF links, Gemini embeddings: limited by the embedder) pass untouched.
"""

from collections.abc import Awaitable, Callable

import httpx

from app.integrations.limits.rate_limiter import RateLimiter

SOURCE_HOSTS = {
    "api.openalex.org": "src:openalex",
    "www.ebi.ac.uk": "src:europepmc",               # Europe PMC's REST API
    "api.unpaywall.org": "src:unpaywall",
    "api.semanticscholar.org": "src:semantic_scholar",
    "export.arxiv.org": "src:arxiv",
    "api.core.ac.uk": "src:core",
    "eutils.ncbi.nlm.nih.gov": "src:ncbi",          # PubMed + PMC efetch: NCBI counts them together
    "pmc.ncbi.nlm.nih.gov": "src:ncbi",             # the PMC id converter
}


def source_rate_hook(limiter: RateLimiter) -> Callable[[httpx.Request], Awaitable[None]]:
    """An httpx request hook: before each request to a known source host, wait for that source's token."""
    async def wait_for_turn(request: httpx.Request) -> None:
        name = SOURCE_HOSTS.get(request.url.host)
        if name is not None:
            await limiter.acquire(name)
    return wait_for_turn
