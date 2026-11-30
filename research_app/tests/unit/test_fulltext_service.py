"""FullTextService with fakes: a research/analyze run never OCRs (it would time the job out)."""

from contextlib import asynccontextmanager

import app.services.fulltext_service as fts
from app.domain.schemas import ExtractionResult, FetchResult, PaperRecord
from app.services.fulltext_service import FullTextService


class FakeFetcher:
    async def fetch_many(self, papers):
        return {pid: FetchResult(paper_id=pid, document_id=pid * 10) for pid in papers}


class FakeExtractor:
    """Document 10 is a scan, document 20 reads fine."""
    def __init__(self):
        self.extracted = []

    async def extract(self, document_id, *, force=False):
        self.extracted.append(document_id)
        if document_id == 10:
            return ExtractionResult(document_id=10, status="failed", scanned=True,
                                    error="no text layer (scanned PDF): would need OCR")
        return ExtractionResult(document_id=document_id, status="extracted", sections=1)

    async def extract_or_ocr(self, document_id, *, force=False):
        raise AssertionError("a research run must never OCR")

    async def extract_with_ocr(self, document_id, ocr, *, replace_text=False):
        raise AssertionError("a research run must never OCR")


class Section:
    kind, title, text = "results", "Results", "Force rose by 12%."


class FakeDocuments:
    def __init__(self, session):
        pass

    async def sections(self, document_id):
        return [Section()]


async def test_a_scanned_paper_is_left_for_later_and_the_rest_is_read(monkeypatch):
    monkeypatch.setattr(fts, "DocumentRepository", FakeDocuments)

    @asynccontextmanager
    async def unit_of_work():
        yield None

    extractor = FakeExtractor()
    service = FullTextService(FakeFetcher(), extractor, unit_of_work)
    texts = await service.texts_for({1: PaperRecord(source="x", title="Scan"), 2: PaperRecord(source="x", title="OK")})
    assert list(texts) == [2] and extractor.extracted == [10, 20]       # the scan: abstract only, no OCR
