"""
The PDF viewer (click a citation, see the passage highlighted in the real PDF):

    pdf_source      may this user open the PDF? -> its sha256 + file name (no bytes read yet)
    direct_url      a short-lived signed link to the file in the bucket (PDF_DIRECT_LINK_SECONDS > 0), or None
    read            the PDF's bytes (when the API serves the file itself)
    locate          where a citation's quote sits on the PDF's pages (pdf.locate_quote, in a child process; cached)
    paper_document  a paper's stored file as far as this user may open it ("View PDF" in the paper panel)

Who may open a document (DocumentRepository.openable): the user who uploaded it, or the owner of a topic that
contains its paper. Everyone else gets NotFoundError, exactly as for an id that doesn't exist (404, never 403).
The file is read ONLY from the key made from the document's stored sha256: nothing from the request becomes a path.
"""

from dataclasses import dataclass

from app.common.logging import get_logger
from app.domain.errors import ExtractionError, NotFoundError
from app.domain.schemas import PaperDocument, PdfLocation
from app.integrations.extraction.pdf import (LOCATE_MEMORY_MB, LOCATE_TIMEOUT_S, LOCATOR_VERSION,
                                             locate_quote_isolated)
from app.integrations.locate_cache import LocateCache, locate_key
from app.integrations.storage.file_storage import FileStorage, make_key
from app.repositories.document_repository import PDF, DocumentRepository
from app.repositories.session import UnitOfWork

log = get_logger(__name__)


@dataclass(frozen=True)
class PdfSource:
    """A PDF this user may open. The bytes are read only when the API itself sends them."""
    document_id: int
    sha256: str
    filename: str                    # safe to show; for Content-Disposition (still escaped there)


@dataclass(frozen=True)
class _Openable:
    id: int
    sha256: str
    paper_id: int | None
    page_count: int | None
    upload_name: str | None


class PdfViewService:
    def __init__(self, unit_of_work: UnitOfWork, storage: FileStorage, cache: LocateCache | None = None, *,
                 timeout_s: float = LOCATE_TIMEOUT_S, memory_mb: int = LOCATE_MEMORY_MB,
                 direct_link_seconds: int = 0):
        self.unit_of_work = unit_of_work
        self.storage = storage
        self.cache = cache
        self.timeout_s = timeout_s
        self.memory_mb = memory_mb
        self.direct_link_seconds = direct_link_seconds   # 0 = never a direct link: the API sends the bytes

    async def pdf_source(self, user_id: int, document_id: int) -> PdfSource:
        """The access check (NotFoundError for anyone who may not open it), without touching the file."""
        document = await self._openable_pdf(user_id, document_id)
        return PdfSource(document_id=document.id, sha256=document.sha256,
                         filename=pdf_filename(document.upload_name, document.paper_id, document.id))

    async def direct_url(self, source: PdfSource, content_disposition: str) -> str | None:
        """A signed link the browser downloads the PDF from directly (a bucket only, and only when switched on).
        None -> the API serves the bytes: switched off, local storage, or signing failed (logged, not fatal)."""
        if self.direct_link_seconds <= 0:
            return None
        try:
            return await self.storage.direct_url(make_key(source.sha256, "pdf"), expires_s=self.direct_link_seconds,
                                                 content_type=PDF, content_disposition=content_disposition)
        except (ValueError, OSError) as e:
            log.warning("document %s: no direct link, serving the bytes instead: %s", source.document_id, e)
            return None

    async def read(self, source: PdfSource) -> bytes:
        return await self._read(source.document_id, source.sha256)

    async def locate(self, user_id: int, document_id: int, quote: str, passage: str | None = None) -> PdfLocation:
        document = await self._openable_pdf(user_id, document_id)          # access first, then the cache
        key = locate_key(document.sha256, quote, passage or "", LOCATOR_VERSION)
        if self.cache is not None and (hit := await self.cache.get(key)):
            try:
                return PdfLocation.model_validate_json(hit)
            except ValueError:
                pass                                                       # an unreadable entry: locate again
        data = await self._read(document.id, document.sha256)
        try:
            raw = await locate_quote_isolated(data, quote, passage or "", timeout_s=self.timeout_s,
                                              memory_mb=self.memory_mb)
        except ExtractionError as e:                # too slow, too big, unreadable: the viewer still opens the PDF
            log.warning("locating a quote in document %s failed: %s", document.id, e)
            return PdfLocation(page_count=document.page_count or 0, method="none")
        location = PdfLocation.model_validate(raw)
        if self.cache is not None:
            await self.cache.put(key, location.model_dump_json())
        return location

    async def paper_document(self, user_id: int, paper_id: int, topic_id: int | None = None) -> PaperDocument:
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            if not await documents.paper_visible(user_id, paper_id, topic_id):
                raise NotFoundError(f"paper {paper_id} does not exist")
            found = (await documents.paper_docs(user_id, [paper_id])).get(paper_id)
        return PaperDocument(document_id=found[0], pdf=found[1]) if found else PaperDocument()

    # ---------- helpers ----------

    async def _openable_pdf(self, user_id: int, document_id: int) -> _Openable:
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            document = await documents.openable(user_id, document_id)
            if document is None or document.content_type != PDF:
                raise NotFoundError(f"document {document_id} does not exist")
            return _Openable(id=document.id, sha256=document.sha256, paper_id=document.paper_id,
                             page_count=document.page_count,
                             upload_name=await documents.upload_name(user_id, document.id))

    async def _read(self, document_id: int, sha256: str) -> bytes:
        """The bytes, from the key made from the stored sha256 (make_key checks it is 64 hex characters)."""
        try:
            key = make_key(sha256, "pdf")
            return await self.storage.read(key)
        except (ValueError, FileNotFoundError, OSError) as e:
            log.error("document %s: stored PDF missing or unreadable: %s", document_id, type(e).__name__)
            raise NotFoundError(f"document {document_id} does not exist") from None


def pdf_filename(upload_name: str | None, paper_id: int | None, document_id: int) -> str:
    """A name for the browser: the upload's own name (no folders), else paper-<id>.pdf. Always ends in .pdf."""
    name = (upload_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        name = f"paper-{paper_id}.pdf" if paper_id is not None else f"document-{document_id}.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name[-150:]
