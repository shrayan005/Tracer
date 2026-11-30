"""
Extraction service (step 4.4): stored file -> sections in the database.

    read the file from FileStorage -> JATS extractor (in a thread) or PDF extractor (in a CHILD PROCESS with
    time + memory limits, pdf.py: a malformed PDF is killed cleanly; a thread could not be)
    -> document_sections rows -> documents.status = extracted (or failed + reason)
    -> the paper's fulltext_status = "full"

Already extracted? Reused (pass force=True to redo it, e.g. after improving the extractor;
the original file is stored, so no download is needed).

A PDF whose text can't be used, either none (a scan) or garbled (an old publisher's OCR, text_quality.py),
fails as `scanned` (status failed: "needs OCR"); extract_or_ocr() then OCRs it when OCRmyPDF is installed (the
cli's fetch/reextract; research jobs never OCR, uploads call extract_with_ocr themselves to report progress).

A RE-extraction that fails keeps the earlier good text (an extractor bug must not wipe a paper's full text);
only a text layer now found garbled is dropped. Writes lock the document row: one extraction at a time per file.
"""

import asyncio

from app.common.logging import get_logger
from app.domain.errors import ExtractionError, GarbledTextError, NotFoundError, ScannedPdfError
from app.domain.schemas import ExtractionResult
from app.integrations.extraction.jats import extract_jats
from app.integrations.extraction.ocr import Ocr
from app.integrations.extraction.pdf import (PARSE_MEMORY_MB, PARSE_TIMEOUT_S, extract_pdf_isolated,
                                             first_page_text_isolated)
from app.integrations.extraction.sections import Extraction
from app.integrations.extraction.text_quality import is_garbled
from app.integrations.storage.file_storage import FileStorage
from app.repositories.document_repository import DocumentRepository
from app.repositories.paper_repository import PaperRepository
from app.repositories.session import UnitOfWork

log = get_logger(__name__)


class ExtractionService:
    def __init__(self, storage: FileStorage, unit_of_work: UnitOfWork, *, max_pages: int = 100,
                 ocr: Ocr | None = None, parse_timeout_s: float = PARSE_TIMEOUT_S,
                 parse_memory_mb: int = PARSE_MEMORY_MB):
        self.storage = storage
        self.parse_timeout_s = parse_timeout_s      # one PDF parse (child process) is killed after this
        self.parse_memory_mb = parse_memory_mb      # ...or when it needs more memory than this (Linux)
        self.unit_of_work = unit_of_work
        self.max_pages = max_pages
        self.ocr = ocr                      # for extract_or_ocr(); None = OCRmyPDF not installed / disabled

    async def extract_or_ocr(self, document_id: int, *, force: bool = False) -> ExtractionResult:
        """extract(), and if the PDF's text is missing or garbled, OCR it (when OCR is available)."""
        result = await self.extract(document_id, force=force)
        if result.status == "failed" and result.scanned and self.ocr is not None:
            return await self.extract_with_ocr(document_id, self.ocr, replace_text=result.garbled)
        return result

    async def extract(self, document_id: int, *, force: bool = False) -> ExtractionResult:
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            document = await documents.get(document_id)
            if document is None:
                raise NotFoundError(f"document {document_id} does not exist")
            if document.status == "extracted" and not force:
                return _result(document_id, await documents.sections(document_id), reused=True)
            key, content_type = document.storage_key, document.content_type

        data = await self.storage.read(key)
        try:
            extraction = await self._parse(content_type, data)
        except ExtractionError as e:
            # garbled: the old text is that same broken layer, so it goes too
            await self._fail(document_id, str(e), drop_text=isinstance(e, GarbledTextError))
            return ExtractionResult(document_id=document_id, status="failed", error=str(e),
                                    scanned=isinstance(e, ScannedPdfError), garbled=isinstance(e, GarbledTextError))
        return await self._save(document_id, extraction)

    async def extract_with_ocr(self, document_id: int, ocr: Ocr, *, replace_text: bool = False) -> ExtractionResult:
        """A scanned PDF: OCR it (slow: ~1-3 s per page), then extract the text it recognised. The ORIGINAL
        file stays stored unchanged; only the sections come from the OCR'd copy (documents.ocr = True).
        replace_text=True for a garbled text layer: OCR throws the old layer away instead of keeping it."""
        async with self.unit_of_work() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None:
                raise NotFoundError(f"document {document_id} does not exist")
            key = document.storage_key
        try:
            recognised = await ocr.ocr(await self.storage.read(key), replace_text=replace_text)
            extraction = await self._parse("application/pdf", recognised)
            first = await self._first_page_text(recognised)     # the original is only pictures
        except ExtractionError as e:
            error = ("the text is still unreadable after OCR (a poor scan)" if isinstance(e, GarbledTextError)
                     else "OCR found too little text to use" if isinstance(e, ScannedPdfError) else str(e))
            await self._fail(document_id, error)
            return ExtractionResult(document_id=document_id, status="failed", error=error)
        result = await self._save(document_id, extraction, ocr=True)
        return result.model_copy(update={"first_page": first})

    async def _fail(self, document_id: int, error: str, *, drop_text: bool = False) -> None:
        """Mark the file failed, unless it already has text from an EARLIER extraction: a failed re-extract keeps
        that text and status (a new extractor bug or a broken OCR run must not wipe a good paper).
        drop_text=True (the text layer itself is garbled): the old text goes too, nothing may be quoted from it
        any more, and the paper falls back to its abstract."""
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            document = await documents.lock(document_id)
            had_text = document.status == "extracted"
            if had_text and not drop_text:
                log.warning("re-extracting document %d failed, its earlier text is kept: %s", document_id, error)
                return
            document.status, document.error = "failed", error
            if had_text:
                await documents.replace_sections(document_id, [])
                if document.paper_id is not None:
                    paper = await PaperRepository(session).get(document.paper_id)
                    if paper is not None and paper.fulltext_status == "full":
                        paper.fulltext_status = "none"

    async def _save(self, document_id: int, extraction: Extraction, *, ocr: bool = False) -> ExtractionResult:
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            document = await documents.lock(document_id)            # first: another job may be saving this file
            await documents.replace_sections(document_id, [(s.kind, s.title, s.text) for s in extraction.sections])
            document.status, document.error, document.page_count = "extracted", None, extraction.page_count
            document.ocr = ocr
            if document.paper_id is not None:
                paper = await PaperRepository(session).get(document.paper_id)
                paper.fulltext_status = "full"
            return _result(document_id, extraction.sections)

    async def first_page(self, document_id: int) -> str:
        """The raw text of a stored PDF's first page (for an upload's title/authors/year); '' if none."""
        async with self.unit_of_work() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None or document.content_type != "application/pdf":
                return ""
            key = document.storage_key
        return await self._first_page_text(await self.storage.read(key))

    async def _first_page_text(self, data: bytes) -> str:
        return await first_page_text_isolated(data, timeout_s=self.parse_timeout_s, memory_mb=self.parse_memory_mb)

    async def _parse(self, content_type: str, data: bytes) -> Extraction:
        if content_type == "application/xml":
            return await asyncio.to_thread(extract_jats, data)
        if content_type == "application/pdf":
            extraction = await extract_pdf_isolated(data, self.max_pages, timeout_s=self.parse_timeout_s,
                                                    memory_mb=self.parse_memory_mb)
            if await asyncio.to_thread(is_garbled, extraction.sections):
                raise GarbledTextError("the PDF's text layer is garbled (an old OCR): it needs OCR again")
            return extraction
        raise ExtractionError(f"unsupported file type {content_type}")


def _result(document_id: int, sections, reused: bool = False) -> ExtractionResult:
    return ExtractionResult(document_id=document_id, status="extracted", reused=reused, sections=len(sections),
                            characters=sum(len(s.text) for s in sections),
                            kinds=sorted({s.kind for s in sections}))
