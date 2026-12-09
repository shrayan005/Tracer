"""
Full text for a set of papers (step 4.5): fetch (4.3) -> extract (4.4) -> PaperText (context + source).
Papers without a free full text are simply missing from the result: they are summarised from the abstract.
So are scanned PDFs: no OCR inside a research/analyze job (see texts_for).
"""

from app.common.logging import get_logger
from app.domain.errors import AppError
from app.domain.schemas import FetchResult, PaperRecord
from app.repositories.document_repository import DocumentRepository
from app.repositories.session import UnitOfWork
from app.services.extraction_service import ExtractionService
from app.services.fulltext_context import PaperText, paper_text
from app.services.fulltext_fetcher import FullTextFetcher

log = get_logger(__name__)


class FullTextService:
    def __init__(self, fetcher: FullTextFetcher, extractor: ExtractionService, unit_of_work: UnitOfWork):
        self.fetcher = fetcher
        self.extractor = extractor
        self.unit_of_work = unit_of_work

    async def texts_for(self, papers: dict[int, PaperRecord]) -> dict[int, PaperText]:
        """{paper_id: paper} -> {paper_id: PaperText} for the papers whose full text we could get."""
        fetched = await self.fetcher.fetch_many(papers)
        texts: dict[int, PaperText] = {}
        for paper_id, fetch in fetched.items():
            text = await self.text_from(paper_id, fetch)          # one at a time: extraction is CPU work
            if text is not None:
                texts[paper_id] = text
        return texts

    async def fetch_one(self, paper_id: int, paper: PaperRecord) -> FetchResult:
        """The fetch half of texts_for for ONE paper (the flow pipeline fetches each paper as its own task)."""
        return (await self.fetcher.fetch_many({paper_id: paper}))[paper_id]

    async def text_from(self, paper_id: int, fetch: FetchResult) -> PaperText | None:
        """The extract half of texts_for for ONE fetched paper: its PaperText, or None (abstract only)."""
        if fetch.document_id is None:
            return None                                          # paywalled / not found: abstract only
        try:
            # never OCR here: up to minutes per scanned paper, before the report is saved, would make the job
            # time out and lose the run. A scan is left `failed` ("needs OCR") and later runs skip it
            # (fetcher._existing); `cli fetch --retry` or an upload of the PDF OCRs it.
            extraction = await self.extractor.extract(fetch.document_id)
            if extraction.status != "extracted":
                log.info("paper %d: abstract only, %s%s", paper_id, extraction.error,
                         " (needs OCR: not done during a run)" if extraction.scanned else "")
                return None
            async with self.unit_of_work() as session:
                sections = await DocumentRepository(session).sections(fetch.document_id)
        except (AppError, OSError) as e:                         # e.g. the stored file went missing
            log.warning("full text unusable for paper %d: %s", paper_id, e)
            return None
        return paper_text([(s.kind, s.title, s.text) for s in sections])
