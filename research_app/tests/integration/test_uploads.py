"""
The upload service against the real Postgres (rolled back) and a temporary folder, with fake jobs
(no Redis, no worker).
"""

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.errors import ConflictError, InvalidInputError, NotFoundError, QuotaExceededError
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.repositories.models import Document, UserDocument
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.upload_service import UploadService

pytestmark = pytest.mark.integration

PDF = b"%PDF-1.7\n my own triceps study"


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


class FakeJobs:
    def __init__(self, over_budget=False, busy=False):
        self.submitted, self.over_budget, self.busy = [], over_budget, busy

    async def check_can_upload(self, user_id):
        if self.busy:
            raise ConflictError("you already have 2 PDFs being read")

    async def check_budget(self, user_id):
        if self.over_budget:
            raise QuotaExceededError("your daily LLM budget is used up", retry_after=60)

    async def submit(self, kind, params, user_id):
        self.submitted.append((kind, params, user_id))
        return {"kind": kind, "params": params}


@pytest.fixture
async def setup(session, tmp_path):
    users, topics = UserRepository(session), TopicRepository(session)
    ana = await users.get_or_create("ana-upload@example.com")
    ben = await users.get_or_create("ben-upload@example.com")
    ana_topic = await topics.create("triceps", user_id=ana.id)
    ben_topic = await topics.create("biceps", user_id=ben.id)

    @asynccontextmanager
    async def unit_of_work():
        yield session

    def service(jobs=None, max_per_user=50):
        return UploadService(LocalFileStorage(tmp_path), unit_of_work, jobs or FakeJobs(), max_bytes=10_000,
                             max_per_user=max_per_user)
    return ana, ben, ana_topic, ben_topic, service, tmp_path


async def test_upload_stores_file_document_link_and_queues_job(session, setup):
    ana, _, topic, _, service, folder = setup
    jobs = FakeJobs()
    await service(jobs).upload(ana.id, topic.id, PDF, "C:\\docs\\my study.pdf")

    document = await session.scalar(select(Document).where(Document.sha256 == sha256_of(PDF)))
    assert document.origin == "upload" and document.status == "stored" and document.paper_id is None
    assert (folder / make_key(sha256_of(PDF), "pdf")).read_bytes() == PDF
    link = await session.get(UserDocument, (ana.id, document.id))
    assert link.original_filename == "my study.pdf"
    assert jobs.submitted == [("upload", {"topic_id": topic.id, "document_id": document.id,
                                          "filename": "my study.pdf"}, ana.id)]


async def test_same_file_by_two_users_is_stored_once_and_linked_twice(session, setup):
    ana, ben, ana_topic, ben_topic, service, _ = setup
    await service().upload(ana.id, ana_topic.id, PDF, "a.pdf")
    await service().upload(ben.id, ben_topic.id, PDF, "b.pdf")
    documents = list(await session.scalars(select(Document).where(Document.sha256 == sha256_of(PDF))))
    assert len(documents) == 1
    links = list(await session.scalars(select(UserDocument).where(UserDocument.document_id == documents[0].id)))
    assert sorted(link.user_id for link in links) == sorted([ana.id, ben.id])


async def test_someone_elses_topic_looks_missing_and_stores_nothing(session, setup):
    ana, _, _, ben_topic, service, folder = setup
    with pytest.raises(NotFoundError):
        await service().upload(ana.id, ben_topic.id, PDF)
    assert not any(folder.iterdir())


async def test_not_a_pdf_stores_nothing(setup):
    ana, _, topic, _, service, folder = setup
    with pytest.raises(InvalidInputError):
        await service().upload(ana.id, topic.id, b"<html>hi</html>")
    assert not any(folder.iterdir())


async def test_upload_limit_per_user(setup):
    ana, _, topic, _, service, _ = setup
    uploads = service(max_per_user=1)
    await uploads.upload(ana.id, topic.id, PDF)
    with pytest.raises(ConflictError, match="limit of 1"):
        await uploads.upload(ana.id, topic.id, b"%PDF-1.7 a second paper")


async def test_over_budget_stores_nothing(setup):
    ana, _, topic, _, service, folder = setup
    with pytest.raises(QuotaExceededError):
        await service(FakeJobs(over_budget=True)).upload(ana.id, topic.id, PDF)
    assert not any(folder.iterdir())


async def test_too_many_uploads_being_read_stores_nothing(setup):
    ana, _, topic, _, service, folder = setup
    with pytest.raises(ConflictError, match="being read"):
        await service(FakeJobs(busy=True)).upload(ana.id, topic.id, PDF)
    assert not any(folder.iterdir())
