"""
OpenAlex: free catalogue of ~all scholarly works, every field. Our universal backbone.
Docs: https://docs.openalex.org   Free API key (more daily budget): https://openalex.org/settings/api
"""

import asyncio
import re
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

from app.domain.errors import SourceError
from app.domain.schemas import PaperRecord
from app.integrations.sources.base import http_get, last_path_part, normalize_doi, parse_date

BASE_URL = "https://api.openalex.org/works"
PMCID = re.compile(r"PMC\d{4,9}")
PMC_NUMBER = re.compile(r"(?:PMC|/)(\d{4,9})/?$", re.IGNORECASE)     # the end of an OpenAlex ids.pmcid URL
# Repository pages these hosts serve are abstracts or bot-protected viewers, never a downloadable copy (measured on
# the 80 abstract-only papers, 3 Dec 2026: 66 PubMed pages, none with a PDF; PMC pages need a reCAPTCHA)
NOT_A_COPY_HOSTS = ("pubmed.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org")


@dataclass
class OpenAccessCopies:
    """A work's open-access PDF copies as OpenAlex lists them (best_oa_location first, then every location)."""
    pdfs: list[tuple[str, str | None]] = field(default_factory=list)   # (pdf url, license), best first
    pmcid: str | None = None          # PubMed Central id, if OpenAlex knows one
    landings: list[str] = field(default_factory=list)   # open-access REPOSITORY pages without a pdf_url


class OpenAlexClient:
    name = "openalex"

    def __init__(self, client: httpx.AsyncClient, api_key: str | None = None, timeout: float = 30):
        self.client = client          # the SHARED async HTTP client (connection pool)
        self.api_key = api_key
        self.timeout = timeout

    async def search(self, query: str, limit: int = 15, *, year_from: int | None = None,
                     year_to: int | None = None) -> list[PaperRecord]:
        """year_from / year_to: only works published in those years, inclusive (the research-ideas "time travel"
        and backtest evals). Both None: no date filter (normal search)."""
        params = {
            "search": query,
            "per-page": min(limit, 50),
            "filter": "type:article|review|preprint"     # skip book chapters, datasets, etc.
                      + (f",publication_year:>{year_from - 1}" if year_from else "")
                      + (f",to_publication_date:{year_to}-12-31" if year_to else ""),
        }
        if self.api_key:
            params["api_key"] = self.api_key
        response = await http_get(self.client, self.name, BASE_URL, params=params, timeout=self.timeout)
        data = response.json()
        records = [to_record(work, query) for work in data.get("results", [])]
        return [r for r in records if r is not None]     # drop results without a title

    async def references(self, openalex_id: str) -> list[PaperRecord]:
        """The works a paper cites (its reference list), as PaperRecords. Used by the search-recall eval:
        a systematic review's references are a free, expert-made list of the studies on its topic."""
        response = await http_get(self.client, self.name, f"{BASE_URL}/{openalex_id}", timeout=self.timeout,
                                  params={"select": "id,referenced_works", **self._key()})
        ids = [last_path_part(w) for w in response.json().get("referenced_works") or []]
        return await self.works([i for i in ids if i])

    async def works(self, openalex_ids: list[str]) -> list[PaperRecord]:
        """Look up many works by OpenAlex id (50 per request, the API's limit for an OR filter). The requests run
        at the same time (timeline of 1 Dec 2026: one after another they took ~2 s each)."""
        async def batch(ids: list[str]) -> list[PaperRecord]:
            response = await http_get(self.client, self.name, BASE_URL, timeout=self.timeout, params={
                "filter": "openalex_id:" + "|".join(ids), "per-page": 50, **self._key()})
            return [r for r in (to_record(w, "") for w in response.json().get("results", [])) if r]

        batches = await asyncio.gather(*(batch(openalex_ids[start:start + 50])
                                         for start in range(0, len(openalex_ids), 50)))
        return [record for records in batches for record in records]

    async def reference_lists(self, openalex_ids: list[str]) -> dict[str, list[str]]:
        """{work id: the ids of the works it cites} for many works at once (50 per request): the citation
        chasing step (snowball.py) reads the reference lists of its seed papers with one request."""
        lists: dict[str, list[str]] = {}
        ids = list(dict.fromkeys(i for i in openalex_ids if i))
        for start in range(0, len(ids), 50):
            batch = ids[start:start + 50]
            response = await http_get(self.client, self.name, BASE_URL, timeout=self.timeout, params={
                "filter": "openalex_id:" + "|".join(batch), "select": "id,referenced_works",
                "per-page": 50, **self._key()})
            for work in response.json().get("results", []):
                refs = [last_path_part(w) for w in work.get("referenced_works") or []]
                lists[last_path_part(work.get("id")) or ""] = [r for r in refs if r]
        return lists

    async def citing(self, openalex_ids: list[str], limit: int = 50,
                     search: str | None = None) -> list[tuple[PaperRecord, list[str]]]:
        """Works that cite ANY of these works (one request, at most 50 ids): (record, the ids it cites), so the
        caller can count how many of its seeds each one cites. `search` ranks the citing works by relevance to
        some words (without it OpenAlex returns them in no useful order)."""
        ids = list(dict.fromkeys(i for i in openalex_ids if i))[:50]
        if not ids:
            return []
        params = {"filter": "cites:" + "|".join(ids) + ",type:article|review|preprint",
                  "per-page": min(limit, 200), **self._key()}
        if search:
            params["search"] = search
        response = await http_get(self.client, self.name, BASE_URL, params=params, timeout=self.timeout)
        out = []
        for work in response.json().get("results", []):
            record = to_record(work, "")
            if record is not None:
                refs = [last_path_part(w) for w in work.get("referenced_works") or []]
                out.append((record, [r for r in refs if r]))
        return out

    async def open_access_copies(self, *, openalex_id: str | None = None,
                                 doi: str | None = None) -> OpenAccessCopies:
        """Every open-access PDF copy OpenAlex knows for ONE work (by OpenAlex id, else DOI): one request.
        Search results keep only primary_location.pdf_url (often a publisher site that answers 403 to scripts);
        the other locations are mostly repository copies (university repositories, Europe PMC, ...)."""
        ident = openalex_id or (f"doi:{doi}" if doi else None)
        if not ident:
            return OpenAccessCopies()
        try:
            response = await http_get(self.client, self.name, f"{BASE_URL}/{quote(ident, safe=':/')}",
                                      timeout=self.timeout, retries=1,
                                      params={"select": "id,ids,best_oa_location,locations", **self._key()})
        except SourceError as e:
            if e.status == 404:                      # not in OpenAlex: no copies, not an error
                return OpenAccessCopies()
            raise
        try:
            work = response.json()
        except ValueError as e:                      # an HTML error page with HTTP 200
            raise SourceError(self.name, "not JSON") from e
        return parse_open_access_copies(work if isinstance(work, dict) else {})

    def _key(self) -> dict:
        return {"api_key": self.api_key} if self.api_key else {}


def parse_open_access_copies(work: dict) -> OpenAccessCopies:
    """OpenAlex work JSON -> its open-access PDF links, repository pages and PMC id (pure function: easy to test).
    Only locations marked is_oa count: a closed publisher location can have a pdf_url too.
    A repository page without a pdf_url is kept for the landing route (3 Dec 2026: a UPenn ScholarlyCommons
    author manuscript was reachable only this way; its page names the PDF in a citation_pdf_url tag)."""
    copies = OpenAccessCopies()
    locations = [work.get("best_oa_location")] + list(work.get("locations") or [])
    for location in locations:
        if not isinstance(location, dict) or location.get("is_oa") is not True:
            continue
        pdf = location.get("pdf_url")
        if (isinstance(pdf, str) and pdf.startswith(("http://", "https://"))
                and pdf not in [url for url, _ in copies.pdfs]):
            copies.pdfs.append((pdf, location.get("license")))
        page = location.get("landing_page_url")
        source = location.get("source") if isinstance(location.get("source"), dict) else {}
        if (not pdf and source.get("type") == "repository" and isinstance(page, str)
                and page.startswith(("http://", "https://")) and not _host_in(page, NOT_A_COPY_HOSTS)
                and page not in copies.landings):
            copies.landings.append(page)
        for url in (pdf, page):
            if copies.pmcid is None and isinstance(url, str) and (match := PMCID.search(url)):
                copies.pmcid = match.group(0)       # e.g. a Europe PMC / PMC location
    ids = work.get("ids") if isinstance(work.get("ids"), dict) else {}
    # ids.pmcid looks like "https://www.ncbi.nlm.nih.gov/pmc/articles/6729385" (live, 1 Dec 2026): digits, no "PMC"
    pmcid_url = ids.get("pmcid")
    if copies.pmcid is None and isinstance(pmcid_url, str) and (match := PMC_NUMBER.search(pmcid_url)):
        copies.pmcid = f"PMC{match.group(1)}"
    return copies


def _host_in(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        host = httpx.URL(url).host.lower()
    except httpx.InvalidURL:
        return True                   # unreadable address: treat it as not a copy
    return any(host == h or host.endswith("." + h) for h in hosts)


def to_record(work: dict, query: str) -> PaperRecord | None:
    """Convert ONE OpenAlex result into our common PaperRecord shape."""
    title = work.get("display_name") or work.get("title")
    if not title:
        return None
    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    open_access = work.get("open_access") or {}
    ids = work.get("ids") or {}
    return PaperRecord(
        source="openalex",
        title=title.strip(),
        doi=normalize_doi(work.get("doi")),
        openalex_id=last_path_part(work.get("id")),
        pmid=last_path_part(ids.get("pmid")),
        authors=[a["author"]["display_name"] for a in work.get("authorships", [])
                 if a.get("author", {}).get("display_name")],
        venue=source.get("display_name"),
        venue_type=source.get("type"),               # journal / repository / conference ...
        publication_type=work.get("type"),           # article / review / preprint
        year=work.get("publication_year"),
        published_date=parse_date(work.get("publication_date")),
        abstract=reconstruct_abstract(work.get("abstract_inverted_index")),
        citation_count=work.get("cited_by_count"),
        is_open_access=open_access.get("is_oa"),
        is_retracted=bool(work.get("is_retracted")),
        pdf_url=location.get("pdf_url"),
        landing_url=location.get("landing_page_url") or open_access.get("oa_url"),
        found_by_query=query,
    )


def reconstruct_abstract(inverted_index: dict | None) -> str | None:
    """
    OpenAlex stores abstracts as {word: [positions]} for legal reasons, e.g.
        {"Muscle": [0], "activation": [1, 3], "increased": [2]}
    Put every word back at its position to rebuild the text:
        "Muscle activation increased activation"
    """
    if not inverted_index:
        return None
    positions = [(pos, word) for word, places in inverted_index.items() for pos in places]
    return " ".join(word for _, word in sorted(positions)) or None

