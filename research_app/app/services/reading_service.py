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
from app.domain.schemas import (NO_RESULT, AnalyzedPaper, PaperAnalysis, PaperReading, PaperRecord, ReadingBatch,
                                SummarizedPaper)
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


# Read v2 (4 Dec 2026): abstract-only papers are short (~400 input tokens each), so several share one call; on the
# free tiers the number of requests per minute runs out first, not tokens. The model is told to read each paper
# as if it were alone, and every answer goes through the SAME checks against ITS OWN paper's text (a quote copied
# from a neighbouring abstract is not found there and is flagged). Full texts are never batched (their context is
# 15-20k characters each). Not part of ANALYSIS_VERSION: the reading prompt and schema are the same; the batch only
# adds this note (the reading eval compares the two ways on the same papers).
BATCH_NOTE = """

This time SEVERAL papers follow, each inside its own <paper id="N"> tags. Read each one on its own, as if it were
the only paper: never mix results, numbers or quotes between papers; every quote comes from THAT paper's text.
Give each paper AS MANY claims as you would if it were the only paper: every main result its own claim, never
merged or left out to keep the answer short.
Return {"results": [...]}: one reading per paper, each with the paper's id."""
BATCH_TOKENS_PER_PAPER = 2500           # an abstract's reading is short; the batch's answer budget grows with it
# Short abstracts only (8 Dec 2026, READ_ABSTRACT_BATCH_MAX_CHARS): Read v2 lost ~20% of claims batching EVERY
# abstract (results merged). With a limit, only abstracts at or under it share a call; longer ones are read alone.


@dataclass
class ToRead:
    """A paper prepared for reading: what the model sees (body) and what quotes are checked against (source)."""
    paper: PaperRecord
    text: PaperText | None
    based_on: str
    body: str
    source: str


# READ_ABSTRACT_FALLBACK (9 Dec 2026): a full-text reading with NO claims is read once more from the abstract alone.
# The full-text context is trimmed (results 5,000 chars from the start), so a long Results section can hide the
# finding the abstract states plainly. The flag says where the claims came from; they are checked like any others.
ABSTRACT_FALLBACK_FLAG = "claims from the abstract: the full-text reading found none"


class ReadingService:
    def __init__(self, gateway: LlmGateway, max_parallel: int = 2, max_tokens: int = 5000, abstract_batch: int = 1,
                 batch_max_chars: int = 0, prompt: str = READING_PROMPT, abstract_fallback: bool = False):
        self.gateway = gateway
        self.prompt = prompt                  # the reading prompt (findings_eval compares two on the same papers)
        self.max_parallel = max_parallel      # LLM calls at the same time (free tier: keep low)
        self.max_tokens = max_tokens          # summary + analysis in one answer: more than either alone (3000/4000)
        self.abstract_batch = max(1, abstract_batch)    # abstract-only papers per call (1 = one call per paper)
        self.batch_max_chars = max(0, batch_max_chars)  # only abstracts this short are batched (0 = any length)
        self.abstract_fallback = abstract_fallback      # full text gave no claims: read the abstract once more

    def batchable(self, item: ToRead) -> bool:
        """May this paper share a call? Abstract-only and, with batch_max_chars, a SHORT abstract: a short abstract
        holds one or two results, so there is little to merge; a longer one keeps its own call. Full texts never."""
        return item.text is None and (not self.batch_max_chars or len(item.source) <= self.batch_max_chars)

    async def read(self, papers: dict[int, PaperRecord], texts: dict[int, PaperText] | None = None
                   ) -> tuple[dict[int, Reading], list[str]]:
        """{key: paper} -> ({key: Reading}, warnings). A failed call is a warning and leaves that paper out."""
        texts = texts or {}
        semaphore = asyncio.Semaphore(self.max_parallel)
        warnings: list[str] = []
        done: dict[int, Reading] = {}
        prepared: dict[int, ToRead] = {}
        for key, paper in papers.items():
            item = prepare(paper, texts.get(key))
            if item is None:                                   # nothing to read: no LLM call
                done[key] = Reading(SummarizedPaper(summary=None, based_on="title only",
                                                    flags=["no abstract and no free full text"]), None)
            else:
                prepared[key] = item

        async def one(key: int) -> None:
            item = prepared[key]
            async with slot(semaphore, "reading slot"):       # queue span on the timeline if we waited
                try:
                    with span(f"read paper {key}", paper_id=key, full_text=item.text is not None):
                        done[key] = await self._read_one(item, warnings)
                except LlmError as e:
                    log.warning("reading failed for %r: %s", item.paper.title[:60], e)
                    warnings.append(f"could not read: {item.paper.title[:80]}")

        async def batch(keys: list[int]) -> None:
            async with slot(semaphore, "reading slot"):
                try:
                    with span(f"read {len(keys)} abstracts", papers=len(keys)):
                        done.update(await self._read_batch({k: prepared[k] for k in keys}))
                except LlmError as e:
                    log.warning("batched reading failed (%d papers), reading them one by one: %s", len(keys), e)
            await asyncio.gather(*(one(k) for k in keys if k not in done))     # left out or failed: alone

        abstracts = [k for k, item in prepared.items() if self.batchable(item)] if self.abstract_batch > 1 else []
        groups = [abstracts[i:i + self.abstract_batch] for i in range(0, len(abstracts), self.abstract_batch)]
        await asyncio.gather(*(one(k) for k in prepared if k not in abstracts),
                             *(batch(g) if len(g) > 1 else one(g[0]) for g in groups))
        return {key: done[key] for key in papers if key in done}, warnings

    async def _read_one(self, item: ToRead, warnings: list[str] | None = None) -> Reading:
        raw = await self._ask(item)
        reading = checked(raw, item)
        if self.abstract_fallback and item.text is not None and not reading.analysis.analysis.claims:
            reading = await self._claims_from_abstract(item, raw, reading, warnings if warnings is not None else [])
        return reading

    async def _ask(self, item: ToRead) -> PaperReading:
        messages = [{"role": "system", "content": self.prompt.format(what=WHAT[item.based_on])},
                    {"role": "user", "content": f"<paper>\n{item.body}\n</paper>"}]
        reading, _ = await self.gateway.complete_structured(messages, PaperReading, purpose="read",
                                                            max_tokens=self.max_tokens)
        return reading

    async def _claims_from_abstract(self, item: ToRead, raw: PaperReading, reading: Reading,
                                    warnings: list[str]) -> Reading:
        """A full-text reading with no claims, read again from the abstract only (READ_ABSTRACT_FALLBACK). The
        appraisal and summary fields stay the full text's (it saw the methods); only the claims come from the
        abstract. The merged reading goes through checked() against the FULL-TEXT item: its source starts with the
        abstract, so the quotes are verified, the key findings are rebuilt from the claims by to_summary(), and
        based_on stays "full text" (the appraisal's provenance, which quality and backup_facts depend on)."""
        abstract_item = prepare(item.paper, None)          # None: the abstract is shorter than MIN_ABSTRACT_CHARS
        if abstract_item is None:
            return reading
        try:
            with span("read abstract again (no claims in full text)", full_text=False):
                second = await self._ask(abstract_item)
        except LlmError as e:                               # never fail the paper: the full-text reading stands
            log.warning("abstract re-reading failed for %r: %s", item.paper.title[:60], e)
            warnings.append(f"no claims in the full text, and reading the abstract again failed: "
                            f"{item.paper.title[:80]}")
            return reading
        if not checked(second, abstract_item).analysis.analysis.claims:   # drops placeholder claims from `second`
            return reading                                  # the abstract states no result either: unchanged
        merged = checked(raw.model_copy(update={"claims": second.claims}), item)
        merged.analysis.flags.append(ABSTRACT_FALLBACK_FLAG)
        return merged

    async def _read_batch(self, items: dict[int, ToRead]) -> dict[int, Reading]:
        """Several abstract-only papers in one call. Papers the answer leaves out are simply not returned."""
        ids = list(items)                                   # the prompt's ids are 0..n-1, not database ids
        blocks = "\n\n".join(f'<paper id="{i}">\n{items[key].body}\n</paper>' for i, key in enumerate(ids))
        messages = [{"role": "system", "content": self.prompt.format(what=WHAT["abstract"]) + BATCH_NOTE},
                    {"role": "user", "content": blocks}]
        answer, _ = await self.gateway.complete_structured(
            messages, ReadingBatch, purpose="read",
            max_tokens=max(self.max_tokens, BATCH_TOKENS_PER_PAPER * len(ids)))
        out: dict[int, Reading] = {}
        for r in answer.results:
            if 0 <= r.id < len(ids) and ids[r.id] not in out:
                key = ids[r.id]
                out[key] = checked(PaperReading.model_validate(r.model_dump(exclude={"id"})), items[key])
        return out


def prepare(paper: PaperRecord, text: PaperText | None) -> ToRead | None:
    """What one paper's reading is based on; None when there is nothing to read (title only)."""
    abstract = (paper.abstract or "").strip()
    head = f"Title: {paper.title}\nYear: {paper.year or 'unknown'}\n"
    if text is not None:
        body = f"Abstract: {abstract or 'not available'}\n\n{build_context(text.sections, ANALYSIS_BUDGET)}"
        return ToRead(paper, text, "full text", head + body, f"{abstract}\n\n{text.source}")
    if len(abstract) >= MIN_ABSTRACT_CHARS:
        return ToRead(paper, None, "abstract", head + f"Abstract: {abstract}", abstract)
    return None


def checked(reading: PaperReading, item: ToRead) -> Reading:
    """The model's reading of one paper, after code's checks against that paper's own text."""
    based_on, source, text = item.based_on, item.source, item.text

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
