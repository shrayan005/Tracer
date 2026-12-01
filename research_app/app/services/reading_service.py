"""
One reading per paper (cost cut, 26 Nov 2026): the summary AND the analysis from ONE LLM call.

Measured before (llm_calls, 15 research runs): every selected paper was read twice, once by summary_service
(~3k input tokens, ~6.9 calls a run) and once by analysis_service (~3.5k, ~6.1 calls a run): ~85% of a run's
LLM tokens, and the two answers overlap (key findings vs claims: the same results, quoted twice).

    one call     the analysis context (Methods-heavy budget: the appraisal needs it) and no research brief,
                 so the result belongs to the PAPER and can be reused by every topic
    one quote    each claim also gets a plain `statement`; code builds the summary's key findings from the
                 claims (same quotes), so the model copies each quote once
    same checks  the summary's checks (summary_service.check) and the analysis's (verify, placeholder claims,
                 backup_facts) run unchanged, so a reading is never less checked than the two calls were
    same shapes  returns SummarizedPaper + AnalyzedPaper: report, UI, connections and gaps don't change
"""

import asyncio
from dataclasses import dataclass, field

from app.common.logging import get_logger
from app.common.tracing import slot, span
from app.domain.errors import LlmError
from app.domain.schemas import NO_RESULT, AnalyzedPaper, PaperAnalysis, PaperReading, PaperRecord, SummarizedPaper
from app.integrations.llm.gateway import LlmGateway
from app.repositories.analysis_repository import AnalysisRepository
from app.repositories.session import UnitOfWork
from app.services.analysis_service import (ANALYSIS_BUDGET, ANALYSIS_VERSION, MIN_ABSTRACT_CHARS,  # noqa: F401
                                           READING_CLAIM_FIELDS, READING_PROMPT, WHAT, backup_facts,
                                           drop_placeholder_claims, keep_proven_facts, verify)
from app.services.fulltext_context import PaperText, build_context
from app.services.summary_service import check as check_summary

log = get_logger(__name__)

# READING_PROMPT lives in analysis_service (with its rules) so ANALYSIS_VERSION can hash it without an import cycle

@dataclass
class Reading:
    """One paper's reading, in the two shapes the rest of the app already uses."""
    summary: SummarizedPaper
    analysis: AnalyzedPaper | None           # None: title only (nothing to read)


class ReadingService:
    def __init__(self, gateway: LlmGateway, max_parallel: int = 2, max_tokens: int = 5000):
        self.gateway = gateway
        self.max_parallel = max_parallel      # LLM calls at the same time (free tier: keep low)
        self.max_tokens = max_tokens          # summary + analysis in one answer: more than either alone (3000/4000)

    async def read(self, papers: dict[int, PaperRecord], texts: dict[int, PaperText] | None = None
                   ) -> tuple[dict[int, Reading], list[str]]:
        """{key: paper} -> ({key: Reading}, warnings). A failed call is a warning and leaves that paper out."""
        texts = texts or {}
        semaphore = asyncio.Semaphore(self.max_parallel)
        warnings: list[str] = []

        async def run(key: int, paper: PaperRecord) -> tuple[int, Reading | None]:
            async with slot(semaphore, "reading slot"):       # queue span on the timeline if we waited
                try:
                    with span(f"read paper {key}", paper_id=key, full_text=texts.get(key) is not None):
                        return key, await self._read_one(paper, texts.get(key))
                except LlmError as e:
                    log.warning("reading failed for %r: %s", paper.title[:60], e)
                    warnings.append(f"could not read: {paper.title[:80]}")
                    return key, None

        results = await asyncio.gather(*(run(k, p) for k, p in papers.items()))
        return {key: r for key, r in results if r is not None}, warnings

    async def _read_one(self, paper: PaperRecord, text: PaperText | None) -> Reading:
        abstract = (paper.abstract or "").strip()
        if text is not None:
            based_on = "full text"
            body = f"Abstract: {abstract or 'not available'}\n\n{build_context(text.sections, ANALYSIS_BUDGET)}"
            source = f"{abstract}\n\n{text.source}"
        elif len(abstract) >= MIN_ABSTRACT_CHARS:
            based_on, body, source = "abstract", f"Abstract: {abstract}", abstract
        else:                                                  # nothing to read: no LLM call
            return Reading(SummarizedPaper(summary=None, based_on="title only",
                                           flags=["no abstract and no free full text"]), None)
        messages = [{"role": "system", "content": READING_PROMPT.format(what=WHAT[based_on])},
                    {"role": "user", "content": f"<paper>\nTitle: {paper.title}\nYear: {paper.year or 'unknown'}\n"
                                                f"{body}\n</paper>"}]
        reading, _ = await self.gateway.complete_structured(messages, PaperReading, purpose="read",
                                                            max_tokens=self.max_tokens)
        # placeholder claims are dropped BEFORE the checks (analysis_service's own rule), so the summary's key
        # findings and the analysis's claims stay the same list (and 'claim N' warnings need no renumbering)
        holder = AnalyzedPaper.model_construct(
            analysis=PaperAnalysis.model_construct(claims=reading.claims, appraisal=reading.appraisal),
            based_on=based_on, flags=[])
        dropped = drop_placeholder_claims(holder)
        reading.claims = holder.analysis.claims

        summary = reading.to_summary()
        # the NO_RESULT finding is code's own placeholder: "no quote given" for it would be a false warning
        flags = [f for f in check_summary(summary, source) if not f.startswith(f"no quote given for: {NO_RESULT}")]
        summarized = SummarizedPaper(summary=summary, based_on=based_on, flags=flags)

        analysis = reading.to_analysis()
        analyzed = AnalyzedPaper(analysis=analysis, based_on=based_on, flags=verify(analysis, source) + dropped)
        if text is not None:
            backup_facts(analyzed, text.sections)
        return Reading(summarized, analyzed)


# ---------- reuse across topics (30 Nov 2026) ----------
# A reading is stored per PAPER in paper_analyses (analysis + summary + version). Another topic that selects the
# same paper reuses it with no LLM call, while: the version (prompt hash) is current, the summary half was stored,
# and it was not made from the abstract when a full text is available now. The only topic-dependent part of the
# old summary, why_relevant, is filled per topic by CODE from the topic's screening reason (topic_summary).

@dataclass
class ReadOutcome:
    readings: dict[int, Reading]                     # paper_id -> reading (fresh or reused)
    reused: set[int] = field(default_factory=set)    # paper_ids answered from paper_analyses (no LLM call)
    failed: set[int] = field(default_factory=set)    # the call failed: an OLDER stored reading (if any) stands in
    warnings: list[str] = field(default_factory=list)


def is_current(version: str | None, based_on: str | None, has_summary: bool, has_text: bool) -> bool:
    """Can a stored reading be reused for a paper (has_text: a full text is available for it now)?"""
    return (version == ANALYSIS_VERSION and has_summary
            and not (based_on != "full text" and has_text))


def topic_summary(summary: SummarizedPaper | None, reason: str) -> SummarizedPaper | None:
    """The paper's (topic-independent) summary for ONE topic: why_relevant = that topic's screening reason."""
    if summary is None or summary.summary is None:
        return summary
    copy = summary.model_copy(deep=True)
    copy.summary.why_relevant = reason
    return copy


class PaperReader:
    """ReadingService + the paper_analyses store: read only the papers without a current stored reading."""

    def __init__(self, reading: ReadingService, unit_of_work: UnitOfWork):
        self.reading = reading
        self.unit_of_work = unit_of_work

    async def read(self, papers: dict[int, tuple[PaperRecord, PaperText | None]], *, refresh: bool = False
                   ) -> ReadOutcome:
        """{paper_id: (paper, full text or None)} -> readings. refresh=True reads every paper again.
        A failed call is a warning; that paper keeps its stored summary (if any) so the topic still shows one."""
        async with self.unit_of_work() as session:
            rows = await AnalysisRepository(session).get_many(list(papers))
            stored = {pid: (row.version, row.based_on, row.summary, row.analysis) for pid, row in rows.items()}

        out = ReadOutcome(readings={})
        todo: dict[int, PaperRecord] = {}
        for pid, (paper, text) in papers.items():
            version, based_on, summary, analysis = stored.get(pid, (None, None, None, None))
            if not refresh and is_current(version, based_on, summary is not None, text is not None):
                out.readings[pid] = Reading(SummarizedPaper.model_validate(summary),
                                            AnalyzedPaper.model_validate(analysis))
                out.reused.add(pid)
            else:
                todo[pid] = paper
        if not todo:
            return out

        fresh, out.warnings = await self.reading.read(todo, {pid: papers[pid][1] for pid in todo
                                                             if papers[pid][1] is not None})
        for pid, reading in fresh.items():          # a re-reading may only ADD evidence, never lose a proven fact
            if reading.analysis is not None and stored.get(pid, (None,) * 4)[3] is not None:
                paper, text = papers[pid]
                abstract = paper.abstract or ""
                source = f"{abstract}\n\n{text.source}" if text is not None else abstract
                keep_proven_facts(reading.analysis, AnalyzedPaper.model_validate(stored[pid][3]), source)
        async with self.unit_of_work() as session:
            repo = AnalysisRepository(session)
            for pid, reading in fresh.items():
                if reading.analysis is not None:            # title only: nothing was read, nothing to store
                    await repo.save(pid, reading.analysis, ANALYSIS_VERSION, summary=reading.summary)
        out.readings.update(fresh)
        for pid in todo:                                 # failed: an older stored reading is better than none
            if pid not in fresh and stored.get(pid, (None,) * 4)[2] is not None:
                old = stored[pid]
                out.failed.add(pid)
                out.readings[pid] = Reading(SummarizedPaper.model_validate(old[2]), AnalyzedPaper.model_validate(old[3]))
        return out
