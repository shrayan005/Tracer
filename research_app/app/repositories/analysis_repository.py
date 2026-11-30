"""Data access for paper_analyses: one stored reading per paper (claims + appraisal, and the summary)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schemas import AnalyzedPaper, SummarizedPaper
from app.repositories.models import PaperAnalysisRow


class AnalysisRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, paper_id: int) -> PaperAnalysisRow | None:
        return await self.session.get(PaperAnalysisRow, paper_id)

    async def get_many(self, paper_ids: list[int]) -> dict[int, PaperAnalysisRow]:
        if not paper_ids:
            return {}
        rows = await self.session.scalars(select(PaperAnalysisRow).where(PaperAnalysisRow.paper_id.in_(paper_ids)))
        return {row.paper_id: row for row in rows}

    async def save(self, paper_id: int, analyzed: AnalyzedPaper, version: str,
                   summary: SummarizedPaper | None = None) -> None:
        """Insert or replace this paper's analysis (an upsert). `summary`: the topic-independent summary from the
        same reading. Without one, a summary stored under the SAME version and text is kept (code re-checks of a
        stored analysis), but one from another version or text (abstract vs full text) is cleared: it no longer matches the analysis, so it must never
        be reused."""
        row = await self.get(paper_id)
        data = analyzed.model_dump(mode="json")
        summary_data = summary.model_dump(mode="json") if summary is not None else None
        if row is None:
            self.session.add(PaperAnalysisRow(paper_id=paper_id, version=version, based_on=analyzed.based_on,
                                              analysis=data, summary=summary_data))
        else:
            if summary_data is None and row.version == version and row.based_on == analyzed.based_on:
                summary_data = row.summary
            row.version, row.based_on, row.analysis, row.summary = version, analyzed.based_on, data, summary_data
        await self.session.flush()
