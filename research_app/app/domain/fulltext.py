"""Full texts: links, downloads, uploads and extraction (milestone 4)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


# ---------- Full text (milestone 4) ----------

class FullTextLink(BaseModel):
    """One place where a legal free full text of a paper might be (step 4.2 finds, 4.3 downloads)."""
    kind: Literal["xml", "pdf", "landing"]   # xml = JATS, pdf = needs text extraction, landing = an open-access
                                             # page whose own citation_pdf_url tag names the PDF
    url: str
    via: str                             # ncbi_pmc / europepmc / arxiv / metadata / openalex-location / unpaywall /
                                         # core / unpaywall-landing / openalex-landing
    license: str | None = None           # e.g. "cc-by", when the source says


class FoundLinks(BaseModel):
    """What the finder found for one paper (step 4.2): the links, best first, and which lookups failed.
    incomplete=True: a lookup failed for a reason that may pass (timeout, network error, HTTP 5xx/429): an empty
    or failing list then does NOT prove there is no free full text, so the miss cache must not remember it."""
    links: list[FullTextLink] = Field(default_factory=list)
    lookup_failures: list[str] = Field(default_factory=list)    # e.g. "unpaywall lookup: timed out after 23s"
    incomplete: bool = False


class FetchResult(BaseModel):
    """What happened when we tried to get one paper's full text (step 4.3)."""
    paper_id: int
    document_id: int | None = None       # None: no free full text could be downloaded
    kind: Literal["xml", "pdf"] | None = None
    via: str | None = None               # which link worked (FullTextLink.via), e.g. ncbi_pmc / openalex-location
    url: str | None = None
    size_bytes: int | None = None
    reused: bool = False                 # True: already stored earlier, nothing downloaded
    failures: list[str] = Field(default_factory=list)   # why each tried link failed


class UploadMetadata(BaseModel):
    """Who wrote an uploaded PDF and when, read from its first page by an LLM (upload step 3)."""
    title: str = Field(description="the paper's title exactly as printed")
    authors: list[str] = Field(default_factory=list, description='each as "Surname, Initials", e.g. "Ji, Z."')
    year: int | None = Field(None, description="publication year, or null if not printed")
    venue: str | None = Field(None, description="journal or conference name, or null if not printed")


class UploadInfo(BaseModel):
    """One PDF the user uploaded to a topic, and how far reading it got (the topic's Uploads tab)."""
    document_id: int
    filename: str | None = None
    status: Literal["queued", "running", "ready", "failed"]
    job_id: int                                        # the latest upload job (follow it live; retry if failed)
    error: str | None = None
    paper_id: int | None = None                        # set once it is ready
    rank: int | None = None                            # its place among the topic's papers, once rated
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    label: str | None = None                           # "(Ji et al., 2021)": how answers cite it
    abstract: str | None = None                        # the paper's own abstract text (the side panel)
    pages: int | None = None
    ocr: bool = False                                  # read with OCR: the text may contain recognition errors
    size_bytes: int
    created_at: datetime


class ExtractionResult(BaseModel):
    """What happened when a stored file was turned into sections (step 4.4)."""
    document_id: int
    status: Literal["extracted", "failed"]
    sections: int = 0
    characters: int = 0
    kinds: list[str] = Field(default_factory=list)     # e.g. ["introduction", "methods", "results"]
    error: str | None = None
    reused: bool = False                               # True: extracted earlier, nothing re-parsed
    scanned: bool = False                              # failed because the PDF has no text layer (OCR may help)
    garbled: bool = False                              # ... or a broken one (old OCR): OCR must replace it
    first_page: str = ""                               # after OCR: page 1's recognised text (for the metadata)


# ---------- The PDF viewer: open a stored PDF, find a citation's quote on its pages ----------

class PaperDocument(BaseModel):
    """The stored file a paper's text came from, as far as THIS user may open it."""
    document_id: int | None = None   # None: no stored file (abstract only)
    pdf: bool = False                # True only for a PDF this user may open (False: none, or JATS/PMC XML)


class LocateRequest(BaseModel):
    quote: str = Field(min_length=1, max_length=2000)
    passage: str | None = Field(default=None, max_length=20000)   # where the quote came from (the fallback)


class PdfMatch(BaseModel):
    page: int                                          # 1-based
    rects: list[list[float]]                           # [x0, y0, x1, y1] as 0..1 of the page, origin top-left
    score: float                                       # 1.0 exact; fuzzy / passage: word similarity


class PdfLocation(BaseModel):
    """Where a quote is on a PDF's pages: the pages of the ONE best placement, in reading order."""
    page_count: int
    method: Literal["exact", "fuzzy", "passage", "none"]
    matches: list[PdfMatch] = Field(default_factory=list)
