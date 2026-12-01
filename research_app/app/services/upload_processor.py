"""
Reading an uploaded PDF (upload step 3): what the worker does with an 'upload' job.

    check     the topic and the upload still exist and are this user's (deleted meanwhile? stop)
    extract   the shared file -> sections (reused if anyone extracted these bytes before)
    ocr       a scanned PDF (pictures of pages, no text): OCRmyPDF reads it first (step 3b, slow, only
              then); without OCRmyPDF installed it fails with a clear reason
    paper     this user's OWN private Paper (owner_user_id): title, authors, year, venue from the raw text
              of page 1 (page header included) by ONE small LLM call; the abstract is the paper's own
              text, never the LLM's.
              If the LLM fails, the filename becomes the title: an upload never fails over its metadata.
    topic     linked to the topic as found_by "upload", WITHOUT a rank: the report's top 10 stay as they
              were (step 4 makes the Ask tab search it)
    index     chunk + embed it, so questions can find its passages
    rate      the SAME steps as a searched paper (research_service.add_paper): relevance + study type,
              trust, summary, claims + study quality, ranked after the topic's papers. If that fails (an LLM
              limit), the upload still works as a plain "your PDF" and the job says what's missing

Safe to run again (a retried job): extraction is reused, the paper is reused (user_documents.paper_id),
the topic link is merged, and only passages that are missing get embedded.
"""

import re
from datetime import date

from app.common.logging import get_logger
from app.common.tracing import span
from app.common.progress import Progress
from app.domain.errors import ExtractionError, LlmError, NotFoundError
from app.domain.schemas import UploadMetadata
from app.integrations.extraction.ocr import Ocr
from app.integrations.llm.gateway import LlmGateway
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import DocumentSection, Paper
from app.repositories.paper_repository import PaperRepository
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository
from app.services.extraction_service import ExtractionService
from app.services.index_service import IndexService

log = get_logger(__name__)
FRONT_CHARS = 3000          # the first page or so: where title, authors, journal and year are printed

METADATA_PROMPT = """You read the first page of an academic paper and copy out its bibliographic details.
Copy only what is printed in the text; never guess. If something is not there, use null (or [] for authors).
- title: the paper's title, exactly as printed (not the journal name, not a section heading)
- authors: in printed order, each as "Surname, Initials", e.g. "Ji, Z." or "van der Berg, A. B."
- year: the publication year (from "Published", a copyright line or the journal citation), else null
- venue: the journal or conference name, else null"""


class UploadProcessor:
    def __init__(self, extractor: ExtractionService, gateway: LlmGateway, indexer: IndexService | None,
                 unit_of_work: UnitOfWork, ocr: Ocr | None = None, research=None):
        self.extractor = extractor
        self.research = research            # ResearchService: add_paper (None = no rating, e.g. in tests)
        self.ocr = ocr                      # None = OCRmyPDF not installed (or OCR_ENABLED=false)
        self.gateway = gateway
        self.indexer = indexer              # None = questions switched off (INDEX_ENABLED=false)
        self.unit_of_work = unit_of_work

    async def process(self, user_id: int, topic_id: int, document_id: int, filename: str | None,
                      say: Progress) -> int:
        """Run one upload job to the end; returns the user's paper id. Raises (-> job failed) if it can't."""
        async with self.unit_of_work() as session:
            topic = await TopicRepository(session).get(topic_id)
            if topic is None or topic.user_id != user_id:
                raise NotFoundError(f"topic {topic_id} no longer exists")
            link = await DocumentRepository(session).get_link(user_id, document_id)
            if link is None:
                raise NotFoundError("this upload no longer exists")
            paper_id = link.paper_id

        await say("reading the PDF...")
        with span("extract text", document_id=document_id):
            result = await self.extractor.extract(document_id)
        if result.status == "failed" and result.scanned:
            if self.ocr is None:
                why = ("its text is garbled (an old, broken OCR)" if result.garbled
                       else "this PDF is scanned (its pages are pictures, with no text)")
                raise ExtractionError(f"{why} and OCR is not set up on the server, so it can't be read")
            what = "its text is garbled (an old OCR)" if result.garbled else "this PDF is scanned"
            await say(f"{what}: recognising its text with OCR (about 1-3 s per page)...")
            with span("ocr", document_id=document_id):
                result = await self.extractor.extract_with_ocr(document_id, self.ocr, replace_text=result.garbled)
        if result.status == "failed":
            raise ExtractionError(f"could not read this PDF: {result.error}")
        await say(f"read {result.sections} sections ({result.characters:,} characters)")

        if paper_id is None:
            paper_id = await self._create_paper(user_id, document_id, filename, say, result.first_page)
        async with self.unit_of_work() as session:
            await TopicRepository(session).link_paper(topic_id, paper_id,
                                                      [{"source": "upload", "document_id": document_id}])

        if self.indexer is None:
            await say("added to the topic (questions are switched off: INDEX_ENABLED=false)")
            return paper_id
        with span("prepare for questions", paper_id=paper_id):
            index = await self.indexer.index([paper_id], progress=say)
        if index.failed:
            raise RuntimeError(f"could not prepare it for questions: {index.failed[0]}")
        if index.empty:                                       # never say "ready" for a paper nothing can find
            raise ExtractionError("could not prepare it for questions: no usable text was found in this PDF")
        await say(f"ready for questions ({index.passages} passages)" if index.passages
                  else "ready for questions")
        with span("rate and summarise", paper_id=paper_id):
            await self._rate(user_id, topic_id, paper_id, say)
        return paper_id

    async def _rate(self, user_id: int, topic_id: int, paper_id: int, say: Progress) -> None:
        """Relevance, trust, summary, claims: like a searched paper. Never fails the upload."""
        if self.research is None:
            return
        try:
            for warning in await self.research.add_paper(topic_id, user_id, paper_id, progress=say):
                await say(f"note: {warning}")
        except Exception as e:                    # noqa: BLE001 (the PDF is already readable and askable)
            log.warning("rating upload paper %d failed: %s", paper_id, e)
            await say(f"could not rate and summarise it yet ({type(e).__name__}: {str(e)[:160]}); "
                      "it can still be asked about. Retry later from the Uploads tab")

    async def _create_paper(self, user_id: int, document_id: int, filename: str | None, say: Progress,
                            ocr_first_page: str = "") -> int:
        async with self.unit_of_work() as session:
            sections = await DocumentRepository(session).sections(document_id)
        # page 1 as printed: the cleaned sections drop page headers, where title/journal/year often are
        front = ocr_first_page or await self.extractor.first_page(document_id) or front_text(sections)
        meta = await self._metadata(front, sections, filename)
        abstract = next((s.text for s in sections if s.kind == "abstract"), None)
        async with self.unit_of_work() as session:
            paper = await PaperRepository(session).add(Paper(
                owner_user_id=user_id, title=meta.title, authors=meta.authors, year=meta.year,
                venue=meta.venue, abstract=abstract, fulltext_status="full", source_urls={}))
            link = await DocumentRepository(session).get_link(user_id, document_id)
            link.paper_id = paper.id
            paper_id = paper.id
        who = f"{meta.authors[0].split(',')[0]} et al., " if meta.authors else ""
        await say(f'found "{shorten(meta.title)}" ({who}{meta.year or "no year"})')
        return paper_id

    async def _metadata(self, front: str, sections: list[DocumentSection], filename: str | None) -> UploadMetadata:
        """Title, authors, year, venue from the first page. Never raises: falls back to the filename."""
        fallback = UploadMetadata(title=title_from_filename(filename) or first_heading(sections) or "Uploaded PDF")
        if not front:
            return fallback
        messages = [{"role": "system", "content": METADATA_PROMPT},
                    {"role": "user", "content": f"First page:\n\n{front}"}]
        try:
            meta, _ = await self.gateway.complete_structured(messages, UploadMetadata, purpose="upload_metadata",
                                                             max_tokens=600)
        except LlmError as e:
            log.warning("upload metadata failed, using the filename: %s", e)
            return fallback
        return clean_metadata(meta, fallback.title)


# ---------- small pure helpers (unit-tested) ----------

def front_text(sections: list[DocumentSection], limit: int = FRONT_CHARS) -> str:
    """The start of the paper (headings included: the title is often one) for the metadata call."""
    parts = []
    for s in sections:
        parts.append(f"{s.title}\n{s.text}" if s.title else s.text)
        if sum(len(p) for p in parts) >= limit:
            break
    return "\n\n".join(parts)[:limit].strip()


def first_heading(sections: list[DocumentSection]) -> str | None:
    return next((s.title.strip() for s in sections if s.title and s.title.strip()), None)


def title_from_filename(filename: str | None) -> str | None:
    """'triceps_study-2021.pdf' -> 'triceps study 2021'"""
    if not filename:
        return None
    stem = re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE)
    return re.sub(r"[_\-\s]+", " ", stem).strip() or None


def clean_metadata(meta: UploadMetadata, fallback_title: str) -> UploadMetadata:
    """Never trust model output blindly: trim, drop empties, keep years that can be real."""
    title = " ".join(meta.title.split())[:500] or fallback_title
    authors = [" ".join(a.split()) for a in meta.authors if a and a.strip()][:50]
    year = meta.year if meta.year and 1800 <= meta.year <= date.today().year + 1 else None
    venue = " ".join(meta.venue.split())[:300] if meta.venue and meta.venue.strip() else None
    return UploadMetadata(title=title, authors=authors, year=year, venue=venue)


def shorten(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
