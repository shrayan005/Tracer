"""
Full-text fetcher (step 4.3): get ONE stored copy of a paper's full text.

    already stored for this paper?  -> reuse it (no download at all)
    stored but unreadable?          -> skip it for good (abstract only; `fetch --retry` tries again)
    failed permanently recently?    -> skip it (remembered in Redis for 24 h, step 4.7)
    else: links = finder.find(paper)                  (step 4.2, best first)
          try each link with the SafeDownloader       (first one that works wins)
          fingerprint (SHA-256) -> save to FileStorage -> row in `documents`

A paper is remembered as "no free full text" only if every failure was permanent AND every lookup answered:
a lookup that timed out (or a 5xx) may have hidden the one link that works, so the next run must try again.

Same bytes = same fingerprint = stored once, even if two papers or two users lead to the same file.
The file is saved BEFORE the database row: if the row fails, the file is just an unused copy that
the next attempt reuses (same name). The other order could leave a row pointing at no file.
"""

import asyncio
from typing import Protocol

from app.common.logging import get_logger
from app.common.tracing import slot, span
from app.domain.errors import DownloadError
from app.domain.schemas import FetchResult, FoundLinks, PaperRecord
from app.integrations.downloader import Downloaded, Kind
from app.integrations.miss_cache import is_permanent
from app.integrations.storage.file_storage import FileStorage, make_key, sha256_of
from app.repositories.document_repository import DocumentRepository
from app.repositories.session import UnitOfWork

log = get_logger(__name__)


class LinkFinder(Protocol):                   # FullTextFinder (or a fake in tests)
    async def find(self, paper: PaperRecord) -> FoundLinks: ...


class Downloader(Protocol):
    async def download(self, url: str, expect: Kind) -> Downloaded: ...
    async def download_via_landing(self, url: str) -> Downloaded: ...


class Misses(Protocol):                        # MissCache (Redis) or a fake in tests
    async def get(self, paper_id: int) -> str | None: ...
    async def remember(self, paper_id: int, reason: str) -> None: ...


class FullTextFetcher:
    def __init__(self, finder: LinkFinder, downloader: Downloader, storage: FileStorage,
                 unit_of_work: UnitOfWork, *, max_parallel: int = 3, misses: Misses | None = None):
        self.finder = finder
        self.downloader = downloader
        self.storage = storage
        self.unit_of_work = unit_of_work
        self.max_parallel = max_parallel          # downloads at the same time (be polite to publishers)
        self.misses = misses                      # remembers papers with no full text (step 4.7)

    async def fetch(self, paper_id: int, paper: PaperRecord, *, retry_failed: bool = False) -> FetchResult:
        existing = await self._existing(paper_id, retry_failed=retry_failed)
        if existing is not None:
            return existing
        if self.misses is not None and not retry_failed:
            reason = await self.misses.get(paper_id)
            if reason is not None:                # failed permanently recently: don't try again yet
                return FetchResult(paper_id=paper_id, failures=[f"skipped, failed recently: {reason}"])

        failures: list[str] = []
        found = await self.finder.find(paper)
        for link in found.links:
            try:
                # one 'http' span per link (host + path only): the job timeline shows which routes were tried
                with span(f"download {link.via}", kind="http", source=link.via, path=_host_and_path(link.url)):
                    downloaded = (await self.downloader.download_via_landing(link.url) if link.kind == "landing"
                                  else await self.downloader.download(link.url, link.kind))
            except DownloadError as e:
                failures.append(f"{link.via}: {e.reason}")
                continue
            document_id = await self._store(paper_id, downloaded)
            return FetchResult(paper_id=paper_id, document_id=document_id, kind=downloaded.kind, via=link.via,
                               url=downloaded.final_url, size_bytes=len(downloaded.data), failures=failures)
        if not failures:
            failures.append("no free full text found")
        failures += found.lookup_failures                     # e.g. "unpaywall lookup: timed out after 23s"
        if self.misses is not None and is_permanent(failures) and not found.incomplete:
            await self.misses.remember(paper_id, "; ".join(failures))
        return FetchResult(paper_id=paper_id, failures=failures)

    async def fetch_many(self, papers: dict[int, PaperRecord], *, retry_failed: bool = False
                         ) -> dict[int, FetchResult]:
        """fetch() for several papers ({paper_id: paper}), a few downloads at a time."""
        semaphore = asyncio.Semaphore(self.max_parallel)

        async def one(paper_id: int, paper: PaperRecord) -> tuple[int, FetchResult]:
            async with slot(semaphore, "download slot"):
                with span(f"fetch paper {paper_id}", paper_id=paper_id):
                    return paper_id, await self.fetch(paper_id, paper, retry_failed=retry_failed)

        return dict(await asyncio.gather(*(one(pid, p) for pid, p in papers.items())))

    async def _existing(self, paper_id: int, *, retry_failed: bool = False) -> FetchResult | None:
        """A stored, usable document for this paper (XML preferred over PDF), or None.
        Only UNREADABLE stored files (a scan needing OCR, a garbled PDF, a broken file): the paper is skipped
        for good, as abstract only. Downloading again would fetch the same bytes, find the same failed row by
        its fingerprint and fail (or OCR) again every run. retry_failed=True (cli `fetch --retry`) tries anyway."""
        async with self.unit_of_work() as session:
            stored = await DocumentRepository(session).for_paper(paper_id)
        documents = [d for d in stored if d.status != "failed"]
        if stored and not documents and not retry_failed:
            return FetchResult(paper_id=paper_id, failures=[f"stored copy unreadable: {stored[-1].error or 'failed'}"])
        if not documents:
            return None
        best = min(documents, key=lambda d: 0 if d.content_type == "application/xml" else 1)
        return FetchResult(paper_id=paper_id, document_id=best.id,
                           kind="xml" if best.content_type == "application/xml" else "pdf",
                           url=best.source_url, size_bytes=best.size_bytes, reused=True)

    async def _store(self, paper_id: int, downloaded: Downloaded) -> int:
        sha = sha256_of(downloaded.data)
        key = make_key(sha, downloaded.kind)
        await self.storage.save(key, downloaded.data)               # file first (see module docstring)
        async with self.unit_of_work() as session:
            # insert-or-get in ONE statement: two jobs storing the same paper at once must not both insert
            document, created = await DocumentRepository(session).add_or_get(
                sha256=sha, storage_key=key, content_type=downloaded.content_type,
                size_bytes=len(downloaded.data), origin="open_access", source_url=downloaded.final_url,
                paper_id=paper_id, status="stored")
            if not created:
                if document.paper_id is None:                        # e.g. an upload we can now attach
                    document.paper_id = paper_id
                if document.origin == "upload":                      # the same bytes are openly available,
                    document.origin = "open_access"                  # so the file is no longer private
            log.info("stored full text for paper %d: %s, %d KB", paper_id, downloaded.kind,
                     len(downloaded.data) // 1024)
            return document.id


def _host_and_path(url: str) -> str:
    """'https://repo.org/a.pdf?token=x' -> 'repo.org/a.pdf' (for the timeline: a query can hold a key)."""
    return url.split("://", 1)[-1].split("?", 1)[0][:120]
