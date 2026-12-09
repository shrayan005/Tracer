"""
Flow pipeline (8 Dec 2026, FLOW_PIPELINE, off by default): full text and reading per paper, not per stage.

The staged run does "all full texts, then all readings": the first reading starts only when the SLOWEST
download and extraction of the shortlist is done. Here every paper is its own small task chain:

    fetch (download slots) -> extract (one at a time: CPU) -> read (reading slots: the LLM)

so a paper whose full text arrives early is read while the others still download.

Only papers that are CERTAINLY in the final pick are read early: reading costs an LLM call (free-tier quota),
and its result is stored per paper, so we never read a paper the pick may still drop. In prefer_full_text a
paper in the best `k` WITH a full text is never swapped out (only abstract-only papers give their place away),
and the best `keep_top` places are never given away (except by a pick with only a title: no abstract and no
full text, which selection.replace_unreadable replaces, so it is never read early). Every other paper waits for the
final pick, made by the
SAME code as the staged run (research_service), and is read then. Each reading is the same
PaperReader.read call with the same (paper, text), so the saved results are the same; only the order differs.

Limits: downloads use the same number of slots as the fetcher (DOWNLOAD_MAX_PARALLEL), readings the same as
the reading service (SUMMARY_MAX_PARALLEL), and extraction stays one at a time (PDFs parse in a subprocess:
the machine has ~3.7 GB RAM). A blocked LLM provider (integrations/llm/health.py) makes a reading fail fast
with an LlmError, which the reading service turns into a warning, so a block skips readings, it never ends the
run. One paper's unexpected failure (lookup or reading) is a warning for that paper, never the others' end.
With READ_ABSTRACT_BATCH > 1, abstract-only papers are read together after the pick (same batches as staged).
"""

import asyncio

from app.common.logging import get_logger
from app.common.progress import Progress, quiet
from app.common.tracing import annotate, slot, span
from app.domain.schemas import PaperRecord
from app.services.fulltext_context import PaperText
from app.services.reading_service import ReadOutcome
from app.services.selection import ScoredPaper

log = get_logger(__name__)


class FlowRun:
    """One research run's per-paper full text + reading. look_up() replaces fulltext.texts_for() (and starts the
    readings that are already certain); read() replaces reader.read() (waits for those, starts the rest)."""

    def __init__(self, fulltext, reader, pool: list[ScoredPaper], paper_ids: list[int], *, k: int, keep_top: int,
                 fetch_parallel: int, read_parallel: int, say: Progress | None = None,
                 with_abstract: set[int] | None = None):
        self.fulltext = fulltext                 # FullTextService: fetch_one + text_from
        self.reader = reader                     # PaperReader
        self.paper_ids = paper_ids               # index in the run's papers -> database id
        self.place = {sp.index: n for n, sp in enumerate(pool)}
        self.k, self.keep_top = k, keep_top
        # pool indexes whose abstract the reader can use (None: all). A pick with neither that nor a full text is
        # replaced after the pick (selection.replace_unreadable), so it is never certain, even in the best places
        self.with_abstract = with_abstract
        self.say = say or quiet
        # abstract-only papers batched per call (Read v2): read them all together after the pick, as staged does
        self.defer_abstracts = getattr(getattr(reader, "reading", None), "abstract_batch", 1) > 1
        self.fetch_slots = asyncio.Semaphore(max(1, fetch_parallel))
        self.extract_slot = asyncio.Semaphore(1)
        self.read_slots = asyncio.Semaphore(max(1, read_parallel))
        self.reads: dict[int, asyncio.Task] = {}             # paper_id -> its reading (started early or late)
        self.read_with: dict[int, PaperText | None] = {}     # paper_id -> the text its reading was given
        self.warnings: list[str] = []                        # lookups that crashed (staged: the run would end)

    async def look_up(self, items: list[ScoredPaper]) -> dict[int, PaperText]:
        """Like fulltext.texts_for({paper_id: paper}): {paper_id: PaperText} of the papers with a full text,
        in the same order. Each paper is fetched and extracted on its own; a certain pick is read at once."""
        found = await asyncio.gather(*(self._text(sp) for sp in items))
        return {pid: text for pid, text in found if text is not None}

    async def _text(self, sp: ScoredPaper) -> tuple[int, PaperText | None]:
        pid, text = self.paper_ids[sp.index], None
        try:
            with span(f"paper {pid}: full text", paper_id=pid):
                async with slot(self.fetch_slots, "download slot"):
                    fetched = await self.fulltext.fetch_one(pid, sp.paper)
                async with slot(self.extract_slot, "extract slot"):
                    text = await self.fulltext.text_from(pid, fetched)
                annotate(full_text=text is not None)
        except Exception as e:                   # noqa: BLE001 (one paper's lookup never ends the others)
            log.warning("full text lookup failed for paper %d: %s: %s", pid, type(e).__name__, e)
            self.warnings.append(f"full text lookup failed: {sp.paper.title[:80]}")
        if self._certain(sp, text):
            self._start_read(pid, sp.paper, text)
        return pid, text

    def _certain(self, sp: ScoredPaper, text: PaperText | None) -> bool:
        """Is this paper in the final pick whatever the other lookups find? (see the module docstring)"""
        place = self.place.get(sp.index, self.k)
        if text is None and (self.defer_abstracts
                             or (self.with_abstract is not None and sp.index not in self.with_abstract)):
            return False
        return place < self.k and (text is not None or place < self.keep_top)

    def _start_read(self, pid: int, paper: PaperRecord, text: PaperText | None) -> None:
        self.read_with[pid] = text
        self.reads[pid] = asyncio.create_task(self._read(pid, paper, text))

    async def _read(self, pid: int, paper: PaperRecord, text: PaperText | None) -> ReadOutcome:
        async with slot(self.read_slots, "reading slot"):
            try:
                with span(f"paper {pid}: read", paper_id=pid, full_text=text is not None):
                    outcome = await self.reader.read({pid: (paper, text)})
            except Exception as e:               # noqa: BLE001 (one paper's reading never ends the others)
                log.warning("reading crashed for paper %d: %s: %s", pid, type(e).__name__, e)
                return ReadOutcome(readings={}, warnings=[f"could not read: {paper.title[:80]}"])
        if pid in outcome.readings:
            await self.say(f"read ({'full text' if text is not None else 'abstract'}): {paper.title[:70]}")
        return outcome

    async def read(self, papers: dict[int, tuple[PaperRecord, PaperText | None]]) -> ReadOutcome:
        """Like reader.read(papers) for the final pick: waits for the readings started early, starts the rest,
        and returns them merged as ONE ReadOutcome (in the pick's order)."""
        deferred: dict[int, tuple[PaperRecord, PaperText | None]] = {}
        for pid, (paper, text) in papers.items():
            if pid in self.reads:
                if self.read_with[pid] is not text:      # can't happen (the same lookup gave both): say it loudly
                    log.error("paper %d was read early with another text than the final pick's", pid)
            elif text is None and self.defer_abstracts:
                deferred[pid] = (paper, text)
            else:
                self._start_read(pid, paper, text)
        for pid in set(self.reads) - set(papers):        # can't happen either (only certain picks start early)
            log.error("paper %d was read early but is not in the final pick", pid)
        outcomes = [await self.reads[pid] for pid in papers if pid in self.reads]
        if deferred:                                     # after the single readings: never more calls at once
            outcomes.append(await self.reader.read(deferred))
        merged = ReadOutcome(readings={})
        for outcome in outcomes:
            merged.readings.update(outcome.readings)
            merged.reused |= outcome.reused
            merged.failed |= outcome.failed
            merged.warnings += outcome.warnings
        return merged

    def cancel(self) -> None:
        """A failed run: stop the readings still running (what they saved stays saved)."""
        for task in self.reads.values():
            if not task.done():
                task.cancel()
