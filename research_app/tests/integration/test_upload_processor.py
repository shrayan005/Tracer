"""
Reading an uploaded PDF end to end (upload step 3) against the real Postgres (rolled back): a real PDF made
with PyMuPDF, the real extractor and the real indexer, with a fake LLM and a fake embedder (no network).
"""

from contextlib import asynccontextmanager

import pymupdf
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.errors import AllProvidersFailed, ExtractionError, NotFoundError
from app.domain.schemas import UploadMetadata
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import EMBEDDING_DIMENSIONS, Document, Paper, PaperChunk, TopicPaper
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.extraction_service import ExtractionService
from app.services.index_service import IndexService
from app.services.upload_processor import UploadProcessor

pytestmark = pytest.mark.integration

BODY = ("Ten trained men performed elbow extensions at three shoulder angles while surface EMG was recorded "
        "from the long, lateral and medial heads of the triceps brachii. ") * 6


def make_pdf(title="Triceps activation across shoulder angles", pages=2) -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        if n == 0:
            page.insert_text((50, 60), title, fontsize=18)
            page.insert_text((50, 90), "Ana Ji, Ben Lo  -  Journal of Sports Science, 2021", fontsize=10)
        page.insert_textbox(pymupdf.Rect(50, 120, 550, 780), BODY, fontsize=10)
    return doc.tobytes()


def scanned_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(50, 50, 500, 700), fill=(0.9, 0.9, 0.9))     # a picture, no text
    return doc.tobytes()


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


class FakeGateway:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    async def complete_structured(self, messages, schema, *, purpose, max_tokens):
        self.calls += 1
        assert purpose == "upload_metadata" and "Triceps activation" in messages[-1]["content"]
        if self.fail:
            raise AllProvidersFailed([])
        return UploadMetadata(title="Triceps activation across shoulder angles", authors=["Ji, A.", "Lo, B."],
                              year=2021, venue="Journal of Sports Science"), None


class FakeEmbedder:
    name = "fake-embedder"

    def __init__(self):
        self.texts = 0

    async def embed(self, texts, task):
        self.texts += len(texts)
        return [[0.1] * EMBEDDING_DIMENSIONS for _ in texts]


async def say_nothing(message: str) -> None:
    pass


@pytest.fixture
async def world(session, tmp_path):
    users, topics = UserRepository(session), TopicRepository(session)
    ana = await users.get_or_create("ana-process@example.com")
    ben = await users.get_or_create("ben-process@example.com")
    ana_topic = await topics.create("triceps", user_id=ana.id)
    ben_topic = await topics.create("arms", user_id=ben.id)
    storage = LocalFileStorage(tmp_path)

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()

    async def uploaded(user, data, filename="triceps_study.pdf") -> int:
        """What the upload endpoint (step 2) leaves behind: the file, its Document, the user's link."""
        sha = sha256_of(data)
        await storage.save(make_key(sha, "pdf"), data)
        documents = DocumentRepository(session)
        document = await documents.get_by_sha256(sha) or await documents.add(Document(
            sha256=sha, storage_key=make_key(sha, "pdf"), content_type="application/pdf", size_bytes=len(data),
            origin="upload"))
        await documents.link_user(user.id, document.id, filename)
        return document.id

    def processor(gateway=None, embedder=None):
        return UploadProcessor(ExtractionService(storage, unit_of_work), gateway or FakeGateway(),
                               IndexService(unit_of_work, embedder or FakeEmbedder()), unit_of_work)
    return ana, ben, ana_topic, ben_topic, uploaded, processor


async def chunks(session, paper_id) -> int:
    return await session.scalar(select(func.count()).select_from(PaperChunk).where(PaperChunk.paper_id == paper_id))


async def test_upload_becomes_a_private_indexed_paper_in_the_topic(session, world):
    ana, _, topic, _, uploaded, processor = world
    document_id = await uploaded(ana, make_pdf())
    messages = []

    async def say(message):
        messages.append(message)
    paper_id = await processor().process(ana.id, topic.id, document_id, "triceps_study.pdf", say)

    paper = await session.get(Paper, paper_id)
    assert paper.owner_user_id == ana.id and paper.fulltext_status == "full"
    assert paper.title == "Triceps activation across shoulder angles" and paper.year == 2021
    assert paper.authors == ["Ji, A.", "Lo, B."] and paper.doi is None
    assert (await DocumentRepository(session).get_link(ana.id, document_id)).paper_id == paper_id
    link = await session.get(TopicPaper, (topic.id, paper_id))
    assert link.found_by == [{"source": "upload", "document_id": document_id}]
    assert link.rank is None                                     # the report's top 10 are unchanged
    assert await TopicRepository(session).selected(topic.id) == []
    assert await chunks(session, paper_id) > 0                   # searchable by questions
    assert messages[0] == "reading the PDF..." and messages[-1].startswith("ready for questions")


async def test_same_file_two_users_two_private_papers_one_extraction(session, world):
    ana, ben, ana_topic, ben_topic, uploaded, processor = world
    pdf = make_pdf()
    ana_paper = await processor().process(ana.id, ana_topic.id, await uploaded(ana, pdf), None, say_nothing)
    ben_paper = await processor().process(ben.id, ben_topic.id, await uploaded(ben, pdf), None, say_nothing)
    assert ana_paper != ben_paper
    assert (await session.get(Paper, ben_paper)).owner_user_id == ben.id
    assert await chunks(session, ana_paper) > 0 and await chunks(session, ben_paper) > 0
    assert await session.scalar(select(func.count()).select_from(Document)
                                .where(Document.sha256 == sha256_of(pdf))) == 1


async def test_running_again_reuses_everything(session, world):
    ana, _, topic, _, uploaded, processor = world
    document_id = await uploaded(ana, make_pdf())
    first = await processor().process(ana.id, topic.id, document_id, None, say_nothing)
    gateway, embedder = FakeGateway(), FakeEmbedder()
    again = await processor(gateway, embedder).process(ana.id, topic.id, document_id, None, say_nothing)
    assert again == first
    assert gateway.calls == 0 and embedder.texts == 0             # no LLM call, nothing re-embedded


async def test_metadata_llm_failure_falls_back_to_the_filename(session, world):
    ana, _, topic, _, uploaded, processor = world
    document_id = await uploaded(ana, make_pdf(), filename="triceps_study-2021.pdf")
    paper_id = await processor(FakeGateway(fail=True)).process(ana.id, topic.id, document_id,
                                                               "triceps_study-2021.pdf", say_nothing)
    paper = await session.get(Paper, paper_id)
    assert paper.title == "triceps study 2021" and paper.authors == [] and paper.year is None


async def test_scanned_pdf_fails_clearly_and_creates_no_paper(session, world):
    ana, _, topic, _, uploaded, processor = world
    document_id = await uploaded(ana, scanned_pdf())
    with pytest.raises(ExtractionError, match="scanned"):
        await processor().process(ana.id, topic.id, document_id, None, say_nothing)
    assert (await DocumentRepository(session).get_link(ana.id, document_id)).paper_id is None
    assert (await session.get(Document, document_id)).status == "failed"


async def test_someone_elses_topic_or_upload_is_refused(session, world):
    ana, ben, ana_topic, ben_topic, uploaded, processor = world
    document_id = await uploaded(ana, make_pdf())
    with pytest.raises(NotFoundError, match="topic"):
        await processor().process(ana.id, ben_topic.id, document_id, None, say_nothing)
    with pytest.raises(NotFoundError, match="upload"):
        await processor().process(ben.id, ben_topic.id, document_id, None, say_nothing)   # not Ben's file
