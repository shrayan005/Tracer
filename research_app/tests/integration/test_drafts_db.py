"""
The drafts table with the v2 fields (draft writer v2), against the real Postgres in WSL: the "revising" status fits
the status column (a plain String(20), no enum or check constraint, so no migration), and the JSONB columns keep
DraftSection.final, DraftPart.support and the new DraftStats counts. Each test is rolled back.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.domain.schemas import Citation, DraftPart, DraftSection, DraftStats
from app.repositories.draft_repository import DraftRepository
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.draft_service import to_info, to_summary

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


async def test_a_revising_draft_with_v2_fields_round_trips(session):
    user = await UserRepository(session).get_or_create("drafts-v2@example.com")
    topic = await TopicRepository(session).create("creatine in older adults", user_id=user.id)
    repo = DraftRepository(session)
    draft = await repo.create(user_id=user.id, topic_id=topic.id, brief={"length": "short"})
    cite = Citation(paper_id=1, label="(Brose et al., 2003)", section="results", quote="lean mass rose", chunk_id=9)
    section = DraftSection(key="s1", heading="Muscle", final=False, parts=[
        DraftPart(text="Lean mass rose.", citation=cite, support="unclear"),
        DraftPart(text="Strength fell.", citation=cite, support="contradicted", flags=["the quote seems to say the "
                                                                                     "opposite"])])
    await repo.update(draft.id, status="revising", sections=[section.model_dump(mode="json")],
                      stats=DraftStats(sentences=2, unclear=1, contradicted_fixed=1, refills=2,
                                       empty_sections_dropped=1).model_dump(mode="json"))
    await session.flush()
    row = await repo.get(draft.id)
    await session.refresh(row)                    # read back what the database stored
    info = to_info(row)
    assert info.status == "revising" and to_summary(row).status == "revising"
    assert info.sections[0].final is False
    assert [p.support for p in info.sections[0].parts] == ["unclear", "contradicted"]
    assert (info.stats.unclear, info.stats.contradicted_fixed, info.stats.refills,
            info.stats.empty_sections_dropped) == (1, 1, 2, 1)


async def test_drafts_saved_before_v2_read_as_final_and_unchecked(session):
    user = await UserRepository(session).get_or_create("drafts-v1@example.com")
    topic = await TopicRepository(session).create("caffeine", user_id=user.id)
    repo = DraftRepository(session)
    draft = await repo.create(user_id=user.id, topic_id=topic.id, brief={})
    await repo.update(draft.id, status="done", stats={"sentences": 1, "checked": 1},
                      sections=[{"key": "s1", "heading": "H", "parts": [{"text": "A claim.", "kind": "claim"}]}])
    await session.flush()
    row = await repo.get(draft.id)
    await session.refresh(row)
    info = to_info(row)
    assert info.sections[0].final is True and info.sections[0].parts[0].support is None
    assert info.stats.unclear == 0 and info.stats.contradicted_fixed == 0
