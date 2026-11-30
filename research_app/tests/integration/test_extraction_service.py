"""Extraction service against the real Postgres (rolled back) and a temporary file folder."""

from contextlib import asynccontextmanager

import pymupdf
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.errors import NotFoundError
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import Document, Paper
from app.repositories.paper_repository import PaperRepository
from app.services.extraction_service import ExtractionService

pytestmark = pytest.mark.integration

JATS = b"""<?xml version="1.0"?><article><front><article-meta><abstract><p>Abstract text.</p></abstract>
</article-meta></front><body>
<sec><title>Introduction</title><p>Why.</p></sec>
<sec><title>Methods</title><p>Ten participants did elbow extensions.</p></sec>
<sec><title>Results</title><p>Force rose by 12%.</p></sec></body></article>"""


@pytest.fixture
async def session():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        db = AsyncSession(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        yield db
        await db.close()
        await transaction.rollback()
    await engine.dispose()


def service_on(session, tmp_path) -> ExtractionService:
    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()
    return ExtractionService(LocalFileStorage(tmp_path), unit_of_work)


async def stored_document(session, tmp_path, data: bytes, kind: str, paper_id: int | None) -> Document:
    sha = sha256_of(data)
    key = make_key(sha, kind)
    await LocalFileStorage(tmp_path).save(key, data)
    return await DocumentRepository(session).add(Document(
        sha256=sha, storage_key=key, content_type=f"application/{kind}", size_bytes=len(data),
        origin="open_access", paper_id=paper_id))


async def test_xml_is_extracted_into_sections(session, tmp_path):
    paper = await PaperRepository(session).add(Paper(title="Triceps"))
    document = await stored_document(session, tmp_path, JATS, "xml", paper.id)
    result = await service_on(session, tmp_path).extract(document.id)

    assert result.status == "extracted" and not result.reused
    assert result.kinds == ["abstract", "introduction", "methods", "results"]
    sections = await DocumentRepository(session).sections(document.id)
    assert [s.position for s in sections] == [0, 1, 2, 3]
    assert sections[2].kind == "methods" and "Ten participants" in sections[2].text
    assert document.status == "extracted" and paper.fulltext_status == "full"


async def test_second_run_reuses_and_force_redoes(session, tmp_path):
    document = await stored_document(session, tmp_path, JATS, "xml", None)
    service = service_on(session, tmp_path)
    first = await service.extract(document.id)
    again = await service.extract(document.id)
    assert again.reused and again.sections == first.sections
    redone = await service.extract(document.id, force=True)
    assert not redone.reused and redone.sections == first.sections
    assert len(await DocumentRepository(session).sections(document.id)) == first.sections   # replaced, not doubled


async def test_scanned_pdf_is_marked_failed_with_the_reason(session, tmp_path):
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(50, 50, 500, 700), fill=(0.9, 0.9, 0.9))     # no text at all
    document = await stored_document(session, tmp_path, doc.tobytes(), "pdf", None)
    result = await service_on(session, tmp_path).extract(document.id)
    assert result.status == "failed" and "scanned PDF" in result.error
    assert document.status == "failed" and "scanned PDF" in document.error


BROKEN = ("Subjects perlornred the for-rr endurance tests ove¡'four successíve weeks, Day of the weelcancl tinre "
          "of daywere keptconstant in e.lch incliviclual. The sub.jects were instructecl to nrairrtain their "
          "normal training progranì during lhe stucly .rnd wer.e asl<ed to incorporate thã experlmenhrl test. ")
CLEAN = ("Subjects performed the four endurance tests over four successive weeks. Day of the week and time of "
         "day were kept constant in each individual. The subjects were instructed to maintain their normal "
         "training program during the study and were asked to incorporate the test into their training. ")


def text_pdf(text: str, pages: int = 3) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), text * 7, fontsize=9)
    return doc.tobytes()


class FakeOcr:
    """What OCRmyPDF --force-ocr does to the broken PDF: a clean text layer."""
    def __init__(self):
        self.replace_text = None

    async def ocr(self, data, *, replace_text=False):
        self.replace_text = replace_text
        return text_pdf(CLEAN)


async def garbled_paper_with_old_text(session, tmp_path):
    """A paper whose PDF was extracted BEFORE the garbled check existed: broken sections, fulltext 'full'."""
    paper = await PaperRepository(session).add(Paper(title="Caffeine 1995", fulltext_status="full"))
    document = await stored_document(session, tmp_path, text_pdf(BROKEN), "pdf", paper.id)
    await DocumentRepository(session).replace_sections(document.id, [("results", "Results", BROKEN)])
    document.status = "extracted"
    return paper, document


async def test_garbled_pdf_is_ocrd_again_replacing_its_text_layer(session, tmp_path):
    paper, document = await garbled_paper_with_old_text(session, tmp_path)
    service, ocr = service_on(session, tmp_path), FakeOcr()
    service.ocr = ocr
    result = await service.extract_or_ocr(document.id, force=True)
    assert result.status == "extracted" and ocr.replace_text is True        # --force-ocr, not --skip-text
    sections = await DocumentRepository(session).sections(document.id)
    assert "successive weeks" in " ".join(s.text for s in sections)
    assert document.ocr and paper.fulltext_status == "full"


async def test_garbled_pdf_without_ocr_drops_its_old_text(session, tmp_path):
    paper, document = await garbled_paper_with_old_text(session, tmp_path)
    result = await service_on(session, tmp_path).extract_or_ocr(document.id, force=True)
    assert result.status == "failed" and result.scanned and result.garbled and "garbled" in result.error
    assert await DocumentRepository(session).sections(document.id) == []     # nothing left to quote from
    assert paper.fulltext_status == "none"                                    # the abstract is used instead


async def test_unknown_document(session, tmp_path):
    with pytest.raises(NotFoundError):
        await service_on(session, tmp_path).extract(999_999_999)


async def test_a_failed_re_extract_keeps_the_earlier_text(session, tmp_path):
    # 30 Nov 2026: a re-extract that failed (e.g. a new extractor bug) deleted good sections and set the
    # paper back to "none"
    paper = await PaperRepository(session).add(Paper(title="Triceps"))
    document = await stored_document(session, tmp_path, JATS, "xml", paper.id)
    service = service_on(session, tmp_path)
    first = await service.extract(document.id)
    document.content_type = "application/x-unknown"                     # now the extractor can't read it
    redone = await service.extract(document.id, force=True)
    assert redone.status == "failed" and "unsupported" in redone.error
    assert len(await DocumentRepository(session).sections(document.id)) == first.sections
    assert document.status == "extracted" and document.error is None and paper.fulltext_status == "full"
