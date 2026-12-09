"""
Semantic Scholar: all fields (strongest in CS and biomedicine). Extras: influential
citation counts and short AI summaries (TLDR).
Without an API key the shared pool is often overloaded (429), so this source is OPTIONAL:
it is only used when SEMANTIC_SCHOLAR_API_KEY is set (free: semanticscholar.org/product/api).

Rate limit: a key allows about 1 request per second. The discovery service runs up to 6
searches at once, so this client spaces its own calls with a lock (same idea as arXiv).
Tested: without the spacing, parallel queries got HTTP 429. Even WITH spacing, the search
endpoint sometimes returns 429 for a few seconds (throttling on their side), so a 429 gets
one retry. It stays a best-effort source: if it still fails, discovery just skips it.
"""

import asyncio
import time

import httpx

from app.domain.errors import SourceError
from app.domain.schemas import PaperRecord
from app.integrations.sources.base import http_get, http_post, normalize_doi, parse_date

BASE_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
BATCH_URL = "https://api.semanticscholar.org/graph/v1/paper/batch"
BATCH_SIZE = 500                  # most ids the batch endpoint takes in one request
# Semantic Scholar only returns the fields you ask for
FIELDS = ("title,abstract,year,venue,externalIds,citationCount,influentialCitationCount,"
          "isOpenAccess,openAccessPdf,publicationDate,authors,publicationTypes,journal,tldr,url")
MIN_SECONDS_BETWEEN_CALLS = 1.1   # keyed limit is ~1 request/second; a little margin
RETRIES = 1                       # one retry after 2 s (measured: more retries mostly failed anyway
                                  # and made each query take ~13 s)


class SemanticScholarClient:
    name = "semantic_scholar"

    def __init__(self, client: httpx.AsyncClient, api_key: str | None = None, timeout: float = 30):
        self.client = client
        self.api_key = api_key
        self.timeout = timeout
        self._lock = asyncio.Lock()     # only ONE Semantic Scholar request at a time
        self._last_call = 0.0           # when the previous request finished

    async def search(self, query: str, limit: int = 15) -> list[PaperRecord]:
        headers = {"x-api-key": self.api_key} if self.api_key else None   # key goes in a HEADER here
        async with self._lock:          # other searches wait here (without blocking the event loop)
            wait = MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            response = await http_get(self.client, self.name, BASE_URL, headers=headers,
                                      timeout=self.timeout, retries=RETRIES,
                                      params={"query": query, "limit": min(limit, 100), "fields": FIELDS})
            self._last_call = time.monotonic()
        records = [to_record(p, query) for p in response.json().get("data", [])]
        return [r for r in records if r is not None]

    async def abstracts(self, dois: list[str]) -> dict[str, str | None]:
        """{doi: abstract or None} for the DOIs Semantic Scholar knows (one POST per BATCH_SIZE DOIs; a DOI it
        does not know is left out). The missing-abstract filler's second source after PubMed (9 Dec 2026): S2 keeps
        abstracts OpenAlex removed for licensing (Elsevier) and PubMed never had (economics, social science)."""
        headers = {"x-api-key": self.api_key} if self.api_key else None
        wanted = list(dict.fromkeys(d for d in (normalize_doi(x) for x in dois) if d))
        found: dict[str, str | None] = {}
        for start in range(0, len(wanted), BATCH_SIZE):
            batch = wanted[start:start + BATCH_SIZE]
            async with self._lock:
                wait = MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - self._last_call)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    response = await http_post(self.client, self.name, BATCH_URL, headers=headers,
                                               timeout=self.timeout, retries=RETRIES,
                                               params={"fields": "externalIds,abstract"},
                                               json={"ids": [f"DOI:{d}" for d in batch]})
                finally:
                    self._last_call = time.monotonic()
            try:
                rows = response.json()
            except ValueError as e:
                raise SourceError(self.name, "batch answer is not JSON") from e
            if not isinstance(rows, list):
                raise SourceError(self.name, "batch answer is not a list")
            # one row per requested id, in the same order; null for an id S2 does not know
            for doi, row in zip(batch, rows):
                if isinstance(row, dict):
                    abstract = (row.get("abstract") or "").strip()
                    found[doi] = abstract or None
        return found


def to_record(paper: dict, query: str) -> PaperRecord | None:
    """Convert ONE Semantic Scholar result into our common PaperRecord shape."""
    if not paper.get("title"):
        return None
    ids = paper.get("externalIds") or {}                 # {"DOI": ..., "PubMed": ..., "ArXiv": ...}
    types = [t.lower() for t in (paper.get("publicationTypes") or [])]
    pdf = (paper.get("openAccessPdf") or {}).get("url")
    return PaperRecord(
        source="semantic_scholar",
        title=paper["title"].strip(),
        doi=normalize_doi(ids.get("DOI")),
        s2_id=paper.get("paperId"),
        pmid=str(ids["PubMed"]) if ids.get("PubMed") else None,     # sometimes a number → text
        arxiv_id=ids.get("ArXiv"),
        authors=[a["name"] for a in paper.get("authors") or [] if a.get("name")],
        venue=paper.get("venue") or ((paper.get("journal") or {}).get("name")),
        venue_type="journal" if "journalarticle" in types else (
            "conference" if "conference" in types else None),
        publication_type="review" if "review" in types else "article",
        pub_types=types,                          # e.g. "metaanalysis", "clinicaltrial", "review"
        year=paper.get("year"),
        published_date=parse_date(paper.get("publicationDate")),
        abstract=paper.get("abstract"),
        tldr=(paper.get("tldr") or {}).get("text"),
        citation_count=paper.get("citationCount"),
        influential_citation_count=paper.get("influentialCitationCount"),
        is_open_access=paper.get("isOpenAccess"),
        pdf_url=pdf or None,                                # "" (empty) → None
        landing_url=paper.get("url"),
        found_by_query=query,
    )
