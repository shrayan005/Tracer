"""
The `fulltext refresh` queries (DbStore) against the real Postgres (rolled back): uploads and unselected papers are
left out, a paper is readable only with an EXTRACTED document, and passages count as "abstract only" until a full
text section is indexed.
"""

import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import Document, Paper
from app.repositories.paper_repository import PaperRepository
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.chunking import Passage
from app.services.fulltext_refresh import DbStore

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


def store_for(session) -> DbStore:
    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()
    return DbStore(unit_of_work)


async def add_document(session, paper_id: int, status: str) -> None:
    await DocumentRepository(session).add(Document(
        sha256=uuid.uuid4().hex * 2, storage_key=uuid.uuid4().hex, content_type="application/pdf", size_bytes=10,
        origin="open_access", paper_id=paper_id, status=status))


async def test_selected_readable_and_abstract_indexed(session):
    user = await UserRepository(session).get_or_create("refresh@example.com")
    topics = TopicRepository(session)
    topic = await topics.create("triceps", user_id=user.id)
    papers = PaperRepository(session)
    picked, upload, unselected = [await papers.add(Paper(title=t, abstract="a" * 200, owner_user_id=owner))
                                  for t, owner in (("picked", None), ("upload", user.id), ("unselected", None))]
    for rank, p in enumerate((picked, upload, unselected), start=1):
        await topics.link_paper(topic.id, p.id, [])
        await topics.save_screening(topic.id, p.id, relevance=8, reason=f"why {p.title}", study_type="rct")
        if p is not unselected:
            await topics.save_selection(topic.id, p.id, rank=rank, score=0.5, score_parts={}, trust={},
                                        summary={"based_on": "abstract", "summary": None, "flags": []})
    store = store_for(session)

    rows = await store.selected(topic.id)
    assert [(r.paper_id, r.reason, r.summary_based_on) for r in rows] == [(picked.id, "why picked", "abstract")]

    await add_document(session, picked.id, "failed")              # a scan nobody could read: not readable
    assert await store.readable([picked.id]) == set()
    await add_document(session, picked.id, "extracted")
    assert await store.readable([picked.id, unselected.id]) == {picked.id}

    chunks = ChunkRepository(session)
    await chunks.replace(picked.id, [Passage("abstract", "Abstract", 0, "a" * 200)], [[0.1] * 768], "v")
    await chunks.replace(unselected.id, [Passage("abstract", "Abstract", 0, "a" * 200),
                                         Passage("results", "Results", 1, "r" * 200)], [[0.1] * 768] * 2, "v")
    assert await store.abstract_indexed([picked.id, unselected.id, upload.id]) == [picked.id, upload.id]
