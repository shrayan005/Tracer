"""Data access for the drafts table (the draft writer)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import Draft


class DraftRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, *, user_id: int, topic_id: int, brief: dict) -> Draft:
        draft = Draft(user_id=user_id, topic_id=topic_id, brief=brief, status="outlining", perspectives=[],
                      lead=[], sections=[], references=[], stats={})
        self.session.add(draft)
        await self.session.flush()
        return draft

    async def get(self, draft_id: int) -> Draft | None:
        return await self.session.get(Draft, draft_id)

    async def list_for_topic(self, user_id: int, topic_id: int) -> list[Draft]:
        query = (select(Draft).where(Draft.user_id == user_id, Draft.topic_id == topic_id)
                 .order_by(Draft.id.desc()))
        return list(await self.session.scalars(query))

    async def update(self, draft_id: int, **fields) -> Draft | None:
        """Set columns by name (JSONB: always pass a NEW list/dict, or the change isn't saved)."""
        draft = await self.get(draft_id)
        if draft is not None:
            for name, value in fields.items():
                setattr(draft, name, value)
        return draft

    async def delete(self, draft: Draft) -> None:
        await self.session.delete(draft)
