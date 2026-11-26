"""
Extraction service (step 4.4): stored file -> sections in the database.

    read the file from FileStorage -> JATS or PDF extractor (in a worker thread: parsing is CPU work)
    -> document_sections rows -> documents.status = extracted (or failed + reason)
    -> the paper's fulltext_status = "full"

Already extracted? Reused (pass force=True to redo it, e.g. after improving the extractor;
the original file is stored, so no download is needed).
"""

import asyncio

from app.domain.errors import ExtractionError, NotFoundError, ScannedPdfError
from app.domain.schemas import ExtractionResult
from app.integrations.extraction.jats import extract_jats
from app.integrations.extraction.ocr import Ocr
from app.integrations.extraction.pdf import extract_pdf, first_page_text
from app.integrations.extraction.sections import Extraction
from app.integrations.storage.file_storage import FileStorage
from app.repositories.document_repository import DocumentRepository
from app.repositories.paper_repository import PaperRepository
from app.services.fulltext_fetcher import UnitOfWork


class ExtractionService:
    def __init__(self, storage: FileStorage, unit_of_work: UnitOfWork, *, max_pages: int = 100):
        self.storage = storage
        self.unit_of_work = unit_of_work
        self.max_pages = max_pages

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
            extraction = await asyncio.to_thread(self._parse, content_type, data)
        except ExtractionError as e:
            async with self.unit_of_work() as session:
                document = await DocumentRepository(session).get(document_id)
                document.status, document.error = "failed", str(e)
            return ExtractionResult(document_id=document_id, status="failed", error=str(e),
                                    scanned=isinstance(e, ScannedPdfError))
        return await self._save(document_id, extraction)

    async def extract_with_ocr(self, document_id: int, ocr: Ocr) -> ExtractionResult:
        """A scanned PDF: OCR it (slow: ~1-3 s per page), then extract the text it recognised. The ORIGINAL
        file stays stored unchanged; only the sections come from the OCR'd copy (documents.ocr = True)."""
        async with self.unit_of_work() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None:
                raise NotFoundError(f"document {document_id} does not exist")
            key = document.storage_key
        try:
            recognised = await ocr.ocr(await self.storage.read(key))
            extraction = await asyncio.to_thread(self._parse, "application/pdf", recognised)
            first = await asyncio.to_thread(first_page_text, recognised)     # the original is only pictures
        except ExtractionError as e:
            error = "OCR found too little text to use" if isinstance(e, ScannedPdfError) else str(e)
            async with self.unit_of_work() as session:
                document = await DocumentRepository(session).get(document_id)
                document.status, document.error = "failed", error
            return ExtractionResult(document_id=document_id, status="failed", error=error)
        result = await self._save(document_id, extraction, ocr=True)
        return result.model_copy(update={"first_page": first})

    async def _save(self, document_id: int, extraction: Extraction, *, ocr: bool = False) -> ExtractionResult:
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            await documents.replace_sections(document_id, [(s.kind, s.title, s.text) for s in extraction.sections])
            document = await documents.get(document_id)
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
        return await asyncio.to_thread(first_page_text, await self.storage.read(key))

    def _parse(self, content_type: str, data: bytes) -> Extraction:
        if content_type == "application/xml":
            return extract_jats(data)
        if content_type == "application/pdf":
            return extract_pdf(data, max_pages=self.max_pages)
        raise ExtractionError(f"unsupported file type {content_type}")


def _result(document_id: int, sections, reused: bool = False) -> ExtractionResult:
    return ExtractionResult(document_id=document_id, status="extracted", reused=reused, sections=len(sections),
                            characters=sum(len(s.text) for s in sections),
                            kinds=sorted({s.kind for s in sections}))
