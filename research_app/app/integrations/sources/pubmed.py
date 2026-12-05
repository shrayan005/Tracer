"""
PubMed abstracts and publication types (NCBI E-utilities, db=pubmed), for papers that came without an abstract.

Why (search-recall eval, 30 Nov 2026): 10 of the 60 papers the prefilter kept on the creatine case and 16 of 60 on
triceps had no abstract in OpenAlex (publishers may forbid OpenAlex to show it), but most of them have a PMID. Without
an abstract, screening judges from the title alone and the study type falls back to "other" (trust 1).

    efetch   db=pubmed&id=1,2,3&retmode=xml   up to 200 PMIDs per request -> abstract + PublicationType tags + DOI
    esearch  "10.x/a"[doi] OR "10.y/b"[doi]   DOI -> PMID for papers that came without a PMID (several per request;
                                               the answer is a bare id list, so efetch's DOIs map them back)

    search   esearch db=pubmed&term=...&sort=relevance -> PMIDs, then ONE efetch for their records (title, journal,
             year, authors, abstract, MeSH headings): PubMed as a second SEARCH source (2 requests a query). PubMed maps
             "older adults" to the MeSH term Aged, so it finds "elderly" and "older men" titles a word search misses.
    similar  elink cmd=neighbor_score&id=1&id=2  PubMed's "similar articles" of several papers in ONE request
             (best first): citation chasing's similar step (snowball.py)

Same rules as ncbi_pmc.py: no key needed (NCBI_API_KEY raises the limit from 3 to 10 requests a second), the tool
is named, the shared NcbiRateLimit spaces requests out, and a bad answer is a SourceError. The XML comes from
outside, so it is parsed with defusedxml.
"""

import time
from dataclasses import dataclass, field
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as ET
import httpx
from defusedxml import DefusedXmlException

from app.common.tracing import SHOW_QUEUE_AFTER_MS, record_past
from app.domain.errors import SourceError
from app.domain.schemas import PaperRecord
from app.integrations.sources.base import http_get, normalize_doi
from app.integrations.sources.ncbi_pmc import TOOL, NcbiRateLimit, json_object

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
ELINK_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi"
FETCH_BATCH = 200                 # PMIDs per efetch (NCBI suggests at most 200 ids for a GET)
DOI_BATCH = 20                    # DOIs per esearch (an OR query; keeps the URL short)
UNCHECKED_TYPES = {"journal article"}   # carried by nearly every paper: says nothing about the design


@dataclass
class PubMedEntry:
    pmid: str
    abstract: str | None                                  # "BACKGROUND: ... METHODS: ..." for structured abstracts
    pub_types: list[str] = field(default_factory=list)    # lowercase, e.g. "randomized controlled trial"
    doi: str | None = None
    title: str | None = None                              # the rest is read for search results (to_record)
    year: int | None = None
    journal: str | None = None
    authors: list[str] = field(default_factory=list)
    mesh: list[str] = field(default_factory=list)         # MeSH headings, e.g. "Aged", "Muscle Strength"


class PubMedClient:
    name = "pubmed"

    def __init__(self, client: httpx.AsyncClient, timeout: float = 30, api_key: str | None = None,
                 limiter: NcbiRateLimit | None = None):
        self.client = client                          # the SHARED async HTTP client
        self.timeout = timeout
        self.api_key = api_key
        self.limiter = limiter or NcbiRateLimit()
        self.requests = 0                             # requests sent (the eval reports the cost)

    async def fetch(self, pmids: list[str]) -> dict[str, PubMedEntry]:
        """{pmid: entry} for the PMIDs PubMed knows, in batches of FETCH_BATCH. A failed batch raises SourceError."""
        ids = list(dict.fromkeys(p for p in pmids if p and p.isdigit()))
        found: dict[str, PubMedEntry] = {}
        for start in range(0, len(ids), FETCH_BATCH):
            batch = ids[start:start + FETCH_BATCH]
            response = await self._get(EFETCH_URL, {"db": "pubmed", "id": ",".join(batch), "retmode": "xml"})
            for entry in parse_pubmed_xml(response.content, self.name):
                found[entry.pmid] = entry
        return found

    async def pmids_for_dois(self, dois: list[str]) -> list[str]:
        """PMIDs of papers with these DOIs (unordered: map them back with efetch's DOIs). Batches of DOI_BATCH."""
        clean = list(dict.fromkeys(d for d in (normalize_doi(x) for x in dois) if d and '"' not in d))
        pmids: list[str] = []
        for start in range(0, len(clean), DOI_BATCH):
            batch = clean[start:start + DOI_BATCH]
            term = " OR ".join(f'"{doi}"[doi]' for doi in batch)
            response = await self._get(ESEARCH_URL, {"db": "pubmed", "term": term, "retmode": "json",
                                                     "retmax": str(len(batch) * 2)})
            result = json_object(response, self.name).get("esearchresult")
            ids = result.get("idlist") if isinstance(result, dict) else None
            if not isinstance(ids, list):
                raise SourceError(self.name, "esearch answer without an id list")
            pmids += [str(i) for i in ids if str(i).isdigit()]
        return list(dict.fromkeys(pmids))

    async def esearch(self, term: str, limit: int = 15) -> list[str]:
        """PMIDs of the best matches for a query (PubMed's relevance order, MeSH mapping included)."""
        response = await self._get(ESEARCH_URL, {"db": "pubmed", "term": term, "retmode": "json",
                                                 "retmax": str(max(1, limit)), "sort": "relevance"})
        result = json_object(response, self.name).get("esearchresult")
        ids = result.get("idlist") if isinstance(result, dict) else None
        if not isinstance(ids, list):
            raise SourceError(self.name, "esearch answer without an id list")
        return [str(i) for i in ids if str(i).isdigit()]

    async def similar(self, pmids: list[str], top: int = 50) -> dict[str, list[str]]:
        """{pmid: its `top` most similar PubMed articles, best first} for several papers in one request."""
        ids = list(dict.fromkeys(p for p in pmids if p and p.isdigit()))
        if not ids:
            return {}
        response = await self._get(ELINK_URL, {"dbfrom": "pubmed", "db": "pubmed", "id": ids,
                                               "cmd": "neighbor_score", "retmode": "json"})
        return parse_similar(json_object(response, self.name), top)

    async def search(self, query: str, limit: int = 15) -> list[PaperRecord]:
        """PubMed as a search source: esearch, then efetch the hits (2 requests). Same order as PubMed ranks them."""
        pmids = await self.esearch(query, limit)
        if not pmids:
            return []
        entries = await self.fetch(pmids)
        records = [to_record(entries[p], query) for p in pmids if p in entries]
        return [r for r in records if r is not None]

    async def _get(self, url: str, params: dict) -> httpx.Response:
        params = {**params, "tool": TOOL}
        if self.api_key:
            params["api_key"] = self.api_key
        paced_from = time.time_ns()
        await self.limiter.wait()                       # NCBI: at most 3 (10 with a key) requests a second
        if time.time_ns() - paced_from >= SHOW_QUEUE_AFTER_MS * 1_000_000:
            record_past("wait: pubmed rate pacing", "wait", paced_from)
        self.requests += 1
        return await http_get(self.client, self.name, url, params=params, timeout=self.timeout, retries=1)


# ---------- XML -> entries (no network: unit-tested directly) ----------

def parse_pubmed_xml(content: bytes, source: str = "pubmed") -> list[PubMedEntry]:
    """Entries of an efetch db=pubmed answer. Not XML (an HTML error page, a cut-off answer) -> SourceError."""
    try:
        root = ET.fromstring(content)
    except (ParseError, DefusedXmlException, ValueError) as e:
        raise SourceError(source, f"not PubMed XML: {e}") from e
    if root.tag != "PubmedArticleSet":
        raise SourceError(source, f"unexpected XML (<{root.tag}>, not <PubmedArticleSet>)")
    entries = []
    for article in root.findall("PubmedArticle"):
        pmid = (article.findtext("MedlineCitation/PMID") or "").strip()
        if not pmid.isdigit():
            continue
        entries.append(PubMedEntry(pmid=pmid, abstract=_abstract(article), pub_types=_pub_types(article),
                                   doi=_doi(article), title=_title(article), year=_year(article),
                                   journal=(article.findtext("MedlineCitation/Article/Journal/Title") or "").strip()
                                   or None, authors=_authors(article), mesh=_mesh(article)))
    return entries


def parse_similar(answer: dict, top: int) -> dict[str, list[str]]:
    """elink neighbor_score JSON -> {pmid: similar pmids, best first, itself left out}. Odd shapes give nothing."""
    similar: dict[str, list[str]] = {}
    for linkset in answer.get("linksets") or []:
        if not isinstance(linkset, dict) or not linkset.get("ids"):
            continue
        pmid = str(linkset["ids"][0])
        for db in linkset.get("linksetdbs") or []:
            if isinstance(db, dict) and db.get("linkname") == "pubmed_pubmed":
                links = [str(x.get("id") if isinstance(x, dict) else x) for x in db.get("links") or []]
                similar[pmid] = [p for p in links if p.isdigit() and p != pmid][:top]
    return similar


def to_record(entry: PubMedEntry, query: str) -> PaperRecord | None:
    """A PubMed search hit in our common shape (None without a title)."""
    if not entry.title:
        return None
    types = set(entry.pub_types)
    kind = "review" if types & {"review", "systematic review", "meta-analysis"} else "article"
    return PaperRecord(source="pubmed", title=entry.title, pmid=entry.pmid, doi=entry.doi, authors=entry.authors,
                       venue=entry.journal, venue_type="journal" if entry.journal else None, publication_type=kind,
                       pub_types=entry.pub_types, year=entry.year, abstract=entry.abstract,
                       landing_url=f"https://pubmed.ncbi.nlm.nih.gov/{entry.pmid}/", found_by_query=query)


def _title(article: Element) -> str | None:
    node = article.find("MedlineCitation/Article/ArticleTitle")
    title = _text(node).strip().rstrip(".") if node is not None else ""
    return title or None


def _year(article: Element) -> int | None:
    for path in ("MedlineCitation/Article/Journal/JournalIssue/PubDate/Year",
                 "MedlineCitation/Article/ArticleDate/Year"):
        text = (article.findtext(path) or "").strip()
        if text.isdigit():
            return int(text)
    medline = article.findtext("MedlineCitation/Article/Journal/JournalIssue/PubDate/MedlineDate") or ""
    digits = medline.strip()[:4]                       # "1998 Jan-Feb"
    return int(digits) if digits.isdigit() else None


def _authors(article: Element) -> list[str]:
    names = []
    for author in article.findall("MedlineCitation/Article/AuthorList/Author"):
        last, first = (author.findtext("LastName") or "").strip(), (author.findtext("ForeName") or "").strip()
        name = " ".join(p for p in (first, last) if p) or (author.findtext("CollectiveName") or "").strip()
        if name:
            names.append(name)
    return names


def _mesh(article: Element) -> list[str]:
    return [_text(d) for d in article.findall("MedlineCitation/MeshHeadingList/MeshHeading/DescriptorName")
            if _text(d)]


def _text(element: Element) -> str:
    """All text inside, inline markup (<i>, <sup>, <b>) included, on one line."""
    return " ".join("".join(element.itertext()).split())


def _abstract(article: Element) -> str | None:
    """Structured abstracts ("BACKGROUND", "METHODS" ...) become "BACKGROUND: text METHODS: text"."""
    parts = []
    for node in article.findall("MedlineCitation/Article/Abstract/AbstractText"):
        text = _text(node)
        if not text:
            continue
        label = (node.get("Label") or "").strip()
        parts.append(f"{label}: {text}" if label and label.upper() != "UNLABELLED" else text)
    return "\n".join(parts) or None


def _pub_types(article: Element) -> list[str]:
    types = (_text(t).lower() for t in article.findall("MedlineCitation/Article/PublicationTypeList/PublicationType"))
    return list(dict.fromkeys(t for t in types if t and t not in UNCHECKED_TYPES))


def _doi(article: Element) -> str | None:
    for node in article.findall("PubmedData/ArticleIdList/ArticleId"):
        if node.get("IdType") == "doi" and _text(node):
            return normalize_doi(_text(node))
    for node in article.findall("MedlineCitation/Article/ELocationID"):
        if node.get("EIdType") == "doi" and _text(node):
            return normalize_doi(_text(node))
    return None
