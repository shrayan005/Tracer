"""
Full text for EXISTING topics (1 Dec 2026): `python -m app.cli fulltext refresh --all`.

The full-text finder got better routes (OpenAlex locations, CORE, retries; transient misses are never cached), but
a topic researched before that keeps its abstract-only papers: nothing looks for their full text again. This does,
and updates ONLY what depends on the papers that changed:

    1. fetch    selected, non-uploaded papers without a readable full text: fetched again (retry_failed: new routes)
                and extracted (OCR'd when needed and available)
    2. read     every such paper that now has a readable full text, and one whose full text came earlier but whose
                reading or topic summary is still from the abstract (e.g. a --dry-run fetched it): ONE reading call
                each (PaperReader: stored per paper); its summary saved on EVERY topic that selected it
    3. topics   each topic that got a new summary: connections + gaps redone with the stored analyses of its other
                papers kept as they are (keep_stored: no reading call for an outdated paper that didn't change);
                the connection + gap calls are themselves reused when their exact prompt did not change
    4. index    the changed papers whose passages are still the abstract only: re-indexed (refresh for those only)

Not like `summarize <topic>` (resummarize), which re-reads EVERY paper of a topic: here a topic with 1 new full text
costs 1 reading call (+ connections and gaps, ~3.5k tokens measured).
--dry-run stops after step 1 (no LLM call). Its fetched texts are picked up by the next real run (step 2's rule).
"""

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import func, select

from app.common.logging import get_logger
from app.common.progress import Progress, quiet
from app.domain.schemas import FetchResult, PaperRecord, ResearchReport
from app.integrations.llm.run_context import current_user_id
from app.repositories.analysis_repository import AnalysisRepository
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.llm_call_repository import LlmCallRepository
from app.repositories.models import Document, LlmCall, Paper, TopicPaper
from app.repositories.paper_repository import to_record
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository
from app.services.fulltext_context import PaperText, paper_text
from app.services.reading_service import topic_summary
from app.services.synthesis_service import SynthesisInput

log = get_logger(__name__)

# For the --dry-run estimate (llm_calls, last 10 days, 1 Dec 2026): a reading from full text up to ~9.2k tokens
# (6.4k on average, abstracts included); connections ~2.8k + gaps ~0.6k per topic.
READ_TOKENS, TOPIC_TOKENS = 9_000, 3_500


@dataclass
class Selected:
    """One selected paper in one topic (a paper selected by 3 topics is 3 of these)."""
    topic_id: int
    paper_id: int
    paper: PaperRecord
    reason: str                       # the topic's screening reason (the summary's why_relevant)
    summary_based_on: str | None      # what the topic's stored summary was made from (None: no summary)


@dataclass
class RefreshReport:
    tried: int = 0                                          # papers without a readable full text, fetched again
    new_text: dict[int, str] = field(default_factory=dict)  # paper_id -> route that worked (FetchResult.via)
    misses: dict[int, str] = field(default_factory=dict)    # paper_id -> why still no readable full text
    topics: dict[int, tuple[int, int, int]] = field(default_factory=dict)  # topic -> (full texts before, after, papers)
    papers: tuple[int, int, int] = (0, 0, 0)                # distinct selected papers: (full texts before, after, all)
    to_read: list[int] = field(default_factory=list)        # papers with a full text but results from the abstract
    estimate_tokens: int = 0                                # most LLM tokens steps 2-3 should take
    reread: list[int] = field(default_factory=list)         # papers now read from their full text
    summaries_saved: int = 0                                # (topic, paper) summaries replaced
    updated_topics: list[int] = field(default_factory=list)  # topics with a paper summary from its new full text
    resynthesised: list[int] = field(default_factory=list)  # topics whose connections + gaps were redone
    reindexed: int = 0
    passages: int = 0
    tokens: int | None = None                               # LLM tokens used (llm_calls; embeddings left out)
    seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)

    @property
    def by_route(self) -> Counter:
        return Counter(self.new_text.values())


class Store(Protocol):            # the database side (DbStore below, or a fake in tests)
    async def selected(self, topic_id: int | None) -> list[Selected]: ...
    async def readable(self, paper_ids: list[int]) -> set[int]: ...
    async def reading_based_on(self, paper_ids: list[int]) -> dict[int, str]: ...
    async def texts(self, paper_ids: list[int]) -> dict[int, PaperText]: ...
    async def save_summary(self, topic_id: int, paper_id: int, summary: dict) -> None: ...
    async def has_synthesis(self, topic_id: int) -> bool: ...
    async def abstract_indexed(self, paper_ids: list[int]) -> list[int]: ...
    async def tokens_since(self, since: datetime) -> int | None: ...


class FullTextRefresher:
    def __init__(self, fetcher, extractor, reader, store: Store, *, load, synthesis=None, indexer=None):
        self.fetcher = fetcher            # FullTextFetcher
        self.extractor = extractor        # ExtractionService (extract_or_ocr)
        self.reader = reader              # PaperReader: readings stored per paper
        self.store = store
        self.load = load                  # ResearchService.load: a topic's report from the database
        self.synthesis = synthesis        # None: connections + gaps are not redone (ANALYSIS_ENABLED=false)
        self.indexer = indexer            # None: passages are not redone (INDEX_ENABLED=false)

    async def refresh(self, topic_id: int | None = None, *, dry_run: bool = False,
                      progress: Progress | None = None) -> RefreshReport:
        """topic_id=None: every topic. Never raises for one paper or topic: problems become warnings."""
        say, started, since = progress or quiet, time.monotonic(), datetime.now(UTC)
        out = RefreshReport()
        rows = await self.store.selected(topic_id)
        papers = {r.paper_id: r.paper for r in rows}
        before = await self.store.readable(list(papers))

        # 1. fetch + extract the papers without a readable full text
        missing = {pid: p for pid, p in papers.items() if pid not in before}
        out.tried = len(missing)
        await say(f"{len(papers)} selected papers in {len({r.topic_id for r in rows})} topics, "
                  f"{len(missing)} without a readable full text: looking again...")
        fetched = await self.fetcher.fetch_many(missing, retry_failed=True) if missing else {}
        for pid, result in fetched.items():
            await self._extract(pid, result, out)
        after = before | set(out.new_text)
        out.papers = (len(before), len(after), len(papers))
        for t in sorted({r.topic_id for r in rows}):
            ids = {r.paper_id for r in rows if r.topic_id == t}
            out.topics[t] = (len(ids & before), len(ids & after), len(ids))

        # which papers' results are still from the abstract although a full text is readable now
        based_on = await self.store.reading_based_on(sorted(after))
        out.to_read = sorted({r.paper_id for r in rows if r.paper_id in after and r.summary_based_on != "full text"}
                             | {pid for pid, b in based_on.items() if b != "full text"})
        topics_hit = {r.topic_id for r in rows if r.paper_id in out.to_read}
        out.estimate_tokens = len(out.to_read) * READ_TOKENS + len(topics_hit) * TOPIC_TOKENS
        if dry_run or not out.to_read:
            return await self._finish(out, since, started)

        # 2. read them again from their full text (only them), summary saved on every topic that selected them
        await say(f"reading {len(out.to_read)} papers from their full text...")
        texts = await self.store.texts(out.to_read)
        read = await self.reader.read({pid: (papers[pid], texts[pid]) for pid in out.to_read if pid in texts})
        out.warnings += read.warnings
        done = {pid: r for pid, r in read.readings.items()
                if pid not in read.failed and r.summary.based_on == "full text"}
        out.reread = sorted(done)
        for r in rows:
            summary = topic_summary(done[r.paper_id].summary, r.reason) if r.paper_id in done else None
            if summary is not None and summary.summary is not None:
                await self.store.save_summary(r.topic_id, r.paper_id, summary.model_dump(mode="json"))
                out.summaries_saved += 1
                out.updated_topics = sorted({*out.updated_topics, r.topic_id})

        # 3. connections + gaps of every topic that changed (topics never analysed stay so)
        for t in out.updated_topics:
            if self.synthesis is not None and await self.store.has_synthesis(t):
                await say(f"topic #{t}: connections and gaps again...")
                try:
                    await self._resynthesise(await self.load(t))
                    out.resynthesised.append(t)
                except Exception as e:          # one topic must not stop the others (its old synthesis stays)
                    log.warning("topic %d: synthesis failed: %s", t, e)
                    out.warnings.append(f"topic #{t}: connections/gaps not redone: {e}")

        # 4. passages from the full text, for the changed papers still indexed from their abstract only
        if self.indexer is not None:
            todo = await self.store.abstract_indexed(sorted(texts))
            if todo:
                result = await self.indexer.index(todo, refresh=True, progress=say)
                out.reindexed, out.passages = result.indexed, result.passages
                out.warnings += [f"not re-indexed: {f}" for f in result.failed]
        return await self._finish(out, since, started)

    async def _finish(self, out: RefreshReport, since: datetime, started: float) -> RefreshReport:
        out.tokens = await self.store.tokens_since(since)
        out.seconds = round(time.monotonic() - started, 1)
        return out

    async def _extract(self, paper_id: int, result: FetchResult, out: RefreshReport) -> None:
        if result.document_id is None:
            out.misses[paper_id] = "; ".join(result.failures) or "no free full text found"
            return
        try:
            extraction = await self.extractor.extract_or_ocr(result.document_id)   # one at a time: CPU work
        except Exception as e:                  # e.g. the stored file went missing
            log.warning("paper %s: extraction failed", paper_id, exc_info=True)   # keep the traceback
            out.misses[paper_id] = f"extraction failed: {e}"
            return
        if extraction.status == "extracted":
            out.new_text[paper_id] = result.via or "stored earlier"     # reused: a file stored but never extracted
        else:
            out.misses[paper_id] = f"stored, not readable: {extraction.error}"

    async def _resynthesise(self, report: ResearchReport) -> None:
        """Connections + gaps from the stored analyses (the changed papers' are fresh from their reading)."""
        texts = await self.store.texts([p.paper_id for p in report.papers])
        inputs = [SynthesisInput(
            paper_id=p.paper_id, label=p.in_text, study_type=p.study_type, paper=p.paper,
            base_trust=p.base_trust or p.trust, text=texts.get(p.paper_id),
            limitations=list(p.summary.summary.limitations) if p.summary and p.summary.summary else [])
            for p in report.papers]
        await self.synthesis.run(report.topic_id, report.plan.research_brief, report.field_family, inputs,
                                 keep_stored=True)


class DbStore:
    """The refresher's database reads and writes."""

    def __init__(self, unit_of_work: UnitOfWork):
        self.unit_of_work = unit_of_work

    async def selected(self, topic_id: int | None) -> list[Selected]:
        """Selected papers (rank set), uploads left out: an uploaded paper already has its PDF."""
        query = (select(TopicPaper, Paper).join(Paper, TopicPaper.paper_id == Paper.id)
                 .where(TopicPaper.rank.is_not(None), Paper.owner_user_id.is_(None))
                 .order_by(TopicPaper.topic_id, TopicPaper.rank))
        if topic_id is not None:
            query = query.where(TopicPaper.topic_id == topic_id)
        async with self.unit_of_work() as session:
            return [Selected(link.topic_id, paper.id, to_record(paper), link.relevance_reason or "",
                             (link.summary or {}).get("based_on")) for link, paper in (await session.execute(query))]

    async def readable(self, paper_ids: list[int]) -> set[int]:
        if not paper_ids:
            return set()
        async with self.unit_of_work() as session:
            return set(await session.scalars(select(Document.paper_id).distinct().where(
                Document.paper_id.in_(paper_ids), Document.status == "extracted")))

    async def reading_based_on(self, paper_ids: list[int]) -> dict[int, str]:
        async with self.unit_of_work() as session:
            return {pid: row.based_on for pid, row in (await AnalysisRepository(session).get_many(paper_ids)).items()}

    async def texts(self, paper_ids: list[int]) -> dict[int, PaperText]:
        """The stored full texts (extracted XML over PDF, as indexing picks), no download."""
        out: dict[int, PaperText] = {}
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            for pid in paper_ids:
                usable = [d for d in await documents.for_paper(pid) if d.status == "extracted"]
                if usable:
                    best = min(usable, key=lambda d: d.content_type != "application/xml")
                    out[pid] = paper_text([(s.kind, s.title, s.text) for s in await documents.sections(best.id)])
        return out

    async def save_summary(self, topic_id: int, paper_id: int, summary: dict) -> None:
        async with self.unit_of_work() as session:
            await TopicRepository(session).save_summary(topic_id, paper_id, summary)

    async def has_synthesis(self, topic_id: int) -> bool:
        async with self.unit_of_work() as session:
            return await TopicRepository(session).get_synthesis(topic_id) is not None

    async def abstract_indexed(self, paper_ids: list[int]) -> list[int]:
        """Papers whose passages are the abstract only (or none): chunk_paper made them before the full text."""
        async with self.unit_of_work() as session:
            kinds = await ChunkRepository(session).kinds(paper_ids)
        return [pid for pid in paper_ids if set(kinds.get(pid, [])) <= {"abstract"}]

    async def tokens_since(self, since: datetime) -> int | None:
        """LLM tokens of this user's calls since `since` (embeddings left out, like the daily budget)."""
        user_id = current_user_id()
        async with self.unit_of_work() as session:
            if user_id is not None:
                return (await LlmCallRepository(session).user_usage_since(user_id, since))[0]
            return int(await session.scalar(
                select(func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens + LlmCall.thinking_tokens),
                                     0)).where(LlmCall.status == "ok", LlmCall.created_at >= since,
                                               LlmCall.purpose != "embed")))
