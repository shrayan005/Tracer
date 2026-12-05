"""Data access for paper_chunks: the passages questions are answered from (step 7.6)."""

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import PaperChunk
from app.services.chunking import Passage

LOCK_SPACE = 7601            # first key of this table's advisory locks (the second is the paper id)


class ChunkRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def versions(self, paper_ids: list[int]) -> dict[int, str]:
        """{paper id: index_version} for papers that have passages (one version per paper)."""
        if not paper_ids:
            return {}
        rows = await self.session.execute(
            select(PaperChunk.paper_id, func.min(PaperChunk.index_version))
            .where(PaperChunk.paper_id.in_(paper_ids)).group_by(PaperChunk.paper_id))
        return {paper_id: version for paper_id, version in rows}

    async def replace(self, paper_id: int, passages: list[Passage], vectors: list[list[float]], version: str) -> None:
        """A paper's passages, all new: old ones (another version) are removed in the same transaction.
        One writer per paper at a time (a transaction-scoped advisory lock): two jobs indexing the same paper
        would otherwise both delete, then both insert, and the paper's passages would be doubled."""
        await self.session.execute(text("SELECT pg_advisory_xact_lock(:space, :paper_id)"),
                                   {"space": LOCK_SPACE, "paper_id": paper_id})
        await self.session.execute(delete(PaperChunk).where(PaperChunk.paper_id == paper_id))
        self.session.add_all(PaperChunk(paper_id=paper_id, position=p.position, kind=p.kind, title=p.title,
                                        text=p.text, embedding=v, index_version=version)
                             for p, v in zip(passages, vectors, strict=True))
        await self.session.flush()

    async def stale(self, version: str) -> list[int]:
        """Papers whose passages were made by another embedding model or chunker (re-index them after a switch)."""
        rows = await self.session.scalars(
            select(PaperChunk.paper_id).where(PaperChunk.index_version != version).distinct()
            .order_by(PaperChunk.paper_id))
        return list(rows)

    async def count(self, paper_ids: list[int]) -> int:
        return await self.session.scalar(select(func.count()).where(PaperChunk.paper_id.in_(paper_ids))) or 0

    async def kinds(self, paper_ids: list[int]) -> dict[int, list[str]]:
        """{paper id: its section kinds in reading order} (the research agent's read_section tool)."""
        if not paper_ids:
            return {}
        rows = await self.session.execute(
            select(PaperChunk.paper_id, PaperChunk.kind, func.min(PaperChunk.position))
            .where(PaperChunk.paper_id.in_(paper_ids)).group_by(PaperChunk.paper_id, PaperChunk.kind)
            .order_by(PaperChunk.paper_id, func.min(PaperChunk.position)))
        kinds: dict[int, list[str]] = {}
        for paper_id, kind, _ in rows:
            kinds.setdefault(paper_id, []).append(kind)
        return kinds

    async def texts_of_kinds(self, paper_ids: list[int], kinds: tuple[str, ...]) -> dict[int, list[str]]:
        """{paper id: the texts of its passages of these section kinds, in reading order} (research ideas)."""
        if not paper_ids:
            return {}
        rows = await self.session.execute(
            select(PaperChunk.paper_id, PaperChunk.text)
            .where(PaperChunk.paper_id.in_(paper_ids), PaperChunk.kind.in_(kinds))
            .order_by(PaperChunk.paper_id, PaperChunk.position))
        texts: dict[int, list[str]] = {}
        for paper_id, text in rows:
            texts.setdefault(paper_id, []).append(text)
        return texts

    async def section(self, paper_id: int, kind: str, limit: int = 4) -> list[PaperChunk]:
        """The first `limit` passages of one section of one paper, in reading order."""
        query = (select(PaperChunk).where(PaperChunk.paper_id == paper_id, PaperChunk.kind == kind)
                 .order_by(PaperChunk.position).limit(limit))
        return list(await self.session.scalars(query))
