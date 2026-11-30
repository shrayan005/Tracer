"""
PubMed abstracts and publication types (NCBI E-utilities, db=pubmed), for papers that came without an abstract.

Why (search-recall eval, 30 Nov 2026): 10 of the 60 papers the prefilter kept on the creatine case and 16 of 60 on
triceps had no abstract in OpenAlex (publishers may forbid OpenAlex to show it), but most of them have a PMID. Without
an abstract, screening judges from the title alone and the study type falls back to "other" (trust 1).

    efetch   db=pubmed&id=1,2,3&retmode=xml   up to 200 PMIDs per request -> abstract + PublicationType tags + DOI
    esearch  "10.x/a"[doi] OR "10.y/b"[doi]   DOI -> PMID for papers that came without a PMID (several per request;
                                               the answer is a bare id list, so efetch's DOIs map them back)

Same rules as ncbi_pmc.py: no key needed (NCBI_API_KEY raises the limit from 3 to 10 requests a second), the tool
is named, the shared NcbiRateLimit spaces requests out, and a bad answer is a SourceError. The XML comes from
outside, so it is parsed with defusedxml.
"""

from dataclasses import dataclass, field
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as ET
import httpx
from defusedxml import DefusedXmlException

from app.domain.errors import SourceError
from app.integrations.sources.base import http_get, normalize_doi
from app.integrations.sources.ncbi_pmc import TOOL, NcbiRateLimit, json_object

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
FETCH_BATCH = 200                 # PMIDs per efetch (NCBI suggests at most 200 ids for a GET)
DOI_BATCH = 20                    # DOIs per esearch (an OR query; keeps the URL short)
UNCHECKED_TYPES = {"journal article"}   # carried by nearly every paper: says nothing about the design


@dataclass
class PubMedEntry:
    pmid: str
    abstract: str | None                                  # "BACKGROUND: ... METHODS: ..." for structured abstracts
    pub_types: list[str] = field(default_factory=list)    # lowercase, e.g. "randomized controlled trial"
    doi: str | None = None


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

    async def _get(self, url: str, params: dict) -> httpx.Response:
        params = {**params, "tool": TOOL}
        if self.api_key:
            params["api_key"] = self.api_key
        await self.limiter.wait()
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
                                   doi=_doi(article)))
    return entries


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
