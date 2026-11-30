"""
Uploads after they are read (upload steps 3b, 4, 5) against the real Postgres (rolled back):
OCR for scanned PDFs, asking about uploads, listing and removing them, and that NO other user can
ever see, search, cite or remove them.
"""

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.errors import ConflictError, ExtractionError, NotFoundError
from app.domain.schemas import AnswerSentence
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.repositories.chat_repository import ChatRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.job_repository import JobRepository
from app.repositories.models import Document, Paper, PaperChunk, TopicPaper, UserDocument
from app.repositories.paper_repository import PaperRepository
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.ask_service import Checker
from app.services.extraction_service import ExtractionService
from app.services.index_service import IndexService
from app.services.retrieval_service import Hit
from app.services.upload_processor import UploadProcessor
from app.services.upload_service import UploadService
from tests.integration.test_upload_processor import FakeEmbedder, FakeGateway, make_pdf, say_nothing, scanned_pdf

pytestmark = pytest.mark.integration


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


class FakeOcr:
    """Turns ANY scan into a text PDF (what OCRmyPDF does, without needing it installed)."""
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    async def ocr(self, data, *, replace_text=False):
        self.calls += 1
        self.replace_text = replace_text
        if self.fail:
            raise ExtractionError("OCR failed: tesseract crashed")
        return make_pdf()


class NoJobs:                       # the upload service's job side is not what these tests are about
    async def check_budget(self, user_id):
        pass


@pytest.fixture
async def world(session, tmp_path):
    users, topics = UserRepository(session), TopicRepository(session)
    ana = await users.get_or_create("ana-flow@example.com")
    ben = await users.get_or_create("ben-flow@example.com")
    ana_topic = await topics.create("triceps", user_id=ana.id)
    ana_other = await topics.create("elbow", user_id=ana.id)
    ben_topic = await topics.create("arms", user_id=ben.id)
    storage = LocalFileStorage(tmp_path)

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()

    def processor(ocr=None):
        return UploadProcessor(ExtractionService(storage, unit_of_work), FakeGateway(),
                               IndexService(unit_of_work, FakeEmbedder()), unit_of_work, ocr=ocr)

    uploads = UploadService(storage, unit_of_work, NoJobs(), max_bytes=10_000_000, max_per_user=50)

    async def upload(user, topic, data=None, *, run=True, ocr=None, filename="study.pdf"):
        """Store + link (step 2), an upload job row, and (run=True) read it (step 3) -> (document id, job)."""
        data = data or make_pdf()
        sha = sha256_of(data)
        await storage.save(make_key(sha, "pdf"), data)
        documents = DocumentRepository(session)
        document = await documents.get_by_sha256(sha) or await documents.add(Document(
            sha256=sha, storage_key=make_key(sha, "pdf"), content_type="application/pdf", size_bytes=len(data),
            origin="upload"))
        await documents.link_user(user.id, document.id, filename)
        jobs = JobRepository(session)
        job = await jobs.create(user_id=user.id, kind="upload",
                                params={"topic_id": topic.id, "document_id": document.id, "filename": filename})
        if run:
            try:
                await processor(ocr).process(user.id, topic.id, document.id, filename, say_nothing)
                await jobs.finish(job.id, topic.id)
            except ExtractionError as e:
                await jobs.fail(job.id, str(e))
        return document.id, job
    return ana, ben, ana_topic, ana_other, ben_topic, upload, uploads, storage


async def paper_of(session, user, document_id) -> int | None:
    return (await DocumentRepository(session).get_link(user.id, document_id)).paper_id


# ---------- 3b: scanned PDFs ----------

async def test_scanned_pdf_is_read_with_ocr(session, world):
    ana, _, topic, _, _, upload, uploads, _ = world
    ocr = FakeOcr()
    document_id, _ = await upload(ana, topic, scanned_pdf(), ocr=ocr)
    assert ocr.calls == 1
    document = await session.get(Document, document_id)
    assert document.status == "extracted" and document.ocr is True
    assert await session.scalar(select(func.count()).select_from(PaperChunk)
                                .where(PaperChunk.paper_id == await paper_of(session, ana, document_id))) > 0
    [listed] = await uploads.list(ana.id, topic.id)
    assert listed.status == "ready" and listed.ocr is True       # the UI warns: OCR text may have errors


async def test_scanned_pdf_without_ocr_or_with_failing_ocr_fails_clearly(world):
    ana, _, topic, _, _, upload, uploads, _ = world
    scan = scanned_pdf()
    await upload(ana, topic, scan, ocr=None)
    [listed] = await uploads.list(ana.id, topic.id)
    assert listed.status == "failed" and "OCR is not set up" in listed.error
    await upload(ana, topic, scan, ocr=FakeOcr(fail=True))              # a retry, with a broken OCR
    [listed] = await uploads.list(ana.id, topic.id)                     # still ONE row: the newest try
    assert listed.status == "failed" and "tesseract crashed" in listed.error


async def test_normal_pdfs_never_go_through_ocr(world):
    ana, _, topic, _, _, upload, _, _ = world
    ocr = FakeOcr()
    await upload(ana, topic, make_pdf(), ocr=ocr)
    assert ocr.calls == 0


# ---------- 4: asking about uploads ----------

async def test_uploads_are_askable_in_their_topic_only_for_their_owner(session, world):
    ana, ben, ana_topic, ana_other, ben_topic, upload, _, _ = world
    document_id, _ = await upload(ana, ana_topic)
    paper_id = await paper_of(session, ana, document_id)
    chats = ChatRepository(session)
    assert [(pid, rank) for pid, _, rank, _ in await chats.user_papers(ana.id, ana_topic.id)] == [(paper_id, None)]
    assert await chats.user_papers(ana.id, ana_other.id) == []            # not added to her other topic
    assert paper_id not in [pid for pid, *_ in await chats.user_papers(ben.id)]   # never in Ben's papers


async def test_citations_of_an_upload_are_marked_uploaded():
    hit = Hit(chunk_id=1, paper_id=5, kind="results", title="Results", text="Force rose by 12% after training.",
              score=1.0)
    sentence = AnswerSentence(text="Force rose by 12%.", excerpt="E1", quote="Force rose by 12%")
    searched = Checker({"E1": hit}, {5: (3, "(Ji et al., 2021)")}).check(sentence)
    assert searched.citation.uploaded is False and searched.citation.rank == 3
    # yours = in `files` (the user's own uploads), with or without a rank (a rated upload has one)
    mine = Checker({"E1": hit}, {5: (6, "(Ji et al., 2021)")}, {5: "jocmr-10-290.pdf"}).check(sentence)
    assert mine.citation.uploaded is True and mine.citation.rank == 6 and not mine.flags
    assert mine.citation.filename == "jocmr-10-290.pdf"                 # shown in the source card


async def test_upload_names_only_for_the_users_own_papers(session, world):
    ana, ben, ana_topic, _, ben_topic, upload, _, _ = world
    pdf = make_pdf()
    ana_doc, _ = await upload(ana, ana_topic, pdf, filename="mine.pdf")
    await upload(ben, ben_topic, pdf, filename="bens copy.pdf")
    ana_paper = await paper_of(session, ana, ana_doc)
    documents = DocumentRepository(session)
    assert await documents.upload_names(ana.id, [ana_paper]) == {ana_paper: "mine.pdf"}
    assert await documents.upload_names(ben.id, [ana_paper]) == {}        # Ben never learns Ana's filename


async def test_discovery_never_finds_a_private_upload(session, world):
    ana, _, topic, _, _, upload, _, _ = world
    document_id, _ = await upload(ana, topic)
    private = await session.get(Paper, await paper_of(session, ana, document_id))
    assert (private.doi, private.openalex_id, private.pmid) == (None, None, None)   # uploads carry no ids
    private.doi = "10.1234/triceps"                                  # even if one somehow had an id ...
    await session.flush()
    papers = PaperRepository(session)
    assert await papers.find_by_any_id(doi="10.1234/triceps") is None   # ... search results never match it


# ---------- 4: listing and removing ----------

async def test_list_shows_queued_failed_and_ready(world):
    ana, _, topic, _, _, upload, uploads, _ = world
    await upload(ana, topic, make_pdf("Queued paper title"), run=False, filename="queued.pdf")
    await upload(ana, topic, scanned_pdf(), filename="scan.pdf")
    await upload(ana, topic, make_pdf(), filename="good.pdf")
    listed = await uploads.list(ana.id, topic.id)
    assert [(u.filename, u.status) for u in listed] == [("good.pdf", "ready"), ("scan.pdf", "failed"),
                                                         ("queued.pdf", "queued")]
    ready = listed[0]
    assert ready.title == "Triceps activation across shoulder angles" and ready.label == "(Ji & Lo, 2021)"
    assert ready.pages == 2 and ready.paper_id is not None
    assert ready.abstract is None or isinstance(ready.abstract, str)      # the PDF's own text, never the LLM's


async def test_remove_deletes_paper_passages_link_document_and_file(session, world):
    ana, _, topic, _, _, upload, uploads, storage = world
    document_id, _ = await upload(ana, topic)
    paper_id = await paper_of(session, ana, document_id)
    key = (await session.get(Document, document_id)).storage_key
    await uploads.remove(ana.id, topic.id, document_id)
    assert await session.get(Paper, paper_id) is None
    assert await session.scalar(select(func.count()).select_from(PaperChunk)
                                .where(PaperChunk.paper_id == paper_id)) == 0
    assert await session.get(UserDocument, (ana.id, document_id)) is None
    assert await session.get(Document, document_id) is None and not await storage.exists(key)
    assert await uploads.list(ana.id, topic.id) == []


async def test_remove_keeps_what_others_still_use(session, world):
    ana, ben, ana_topic, ana_other, ben_topic, upload, uploads, storage = world
    pdf = make_pdf()
    document_id, _ = await upload(ana, ana_topic, pdf)
    paper_id = await paper_of(session, ana, document_id)
    await upload(ana, ana_other, pdf)                                # the same PDF into her 2nd topic
    assert await paper_of(session, ana, document_id) == paper_id     # ... reuses her paper
    await upload(ben, ben_topic, pdf)                                                            # Ben: same file

    await uploads.remove(ana.id, ana_topic.id, document_id)          # out of ONE topic: paper stays
    assert await session.get(Paper, paper_id) is not None
    assert await session.get(TopicPaper, (ana_topic.id, paper_id)) is None
    assert await uploads.list(ana.id, ana_topic.id) == []

    await uploads.remove(ana.id, ana_other.id, document_id)          # out of the last: Ana's paper goes ...
    assert await session.get(Paper, paper_id) is None
    document = await session.get(Document, document_id)
    assert document is not None and await storage.exists(document.storage_key)   # ... the file stays: Ben's
    assert [u.status for u in await uploads.list(ben.id, ben_topic.id)] == ["ready"]


async def test_remove_while_reading_is_refused(world):
    ana, _, topic, _, _, upload, uploads, _ = world
    document_id, _ = await upload(ana, topic, run=False)
    with pytest.raises(ConflictError, match="still being read"):
        await uploads.remove(ana.id, topic.id, document_id)


# ---------- 5: nobody else can touch them ----------

async def test_another_user_can_not_list_or_remove(world):
    ana, ben, ana_topic, _, ben_topic, upload, uploads, _ = world
    document_id, _ = await upload(ana, ana_topic)
    with pytest.raises(NotFoundError):
        await uploads.list(ben.id, ana_topic.id)                     # Ana's topic looks missing to Ben
    with pytest.raises(NotFoundError):
        await uploads.remove(ben.id, ana_topic.id, document_id)
    with pytest.raises(NotFoundError):
        await uploads.remove(ben.id, ben_topic.id, document_id)      # through his own topic: not his file
    assert [u.status for u in await uploads.list(ana.id, ana_topic.id)] == ["ready"]
