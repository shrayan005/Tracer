"""
Research pipeline (step 3.6): one call runs every step of milestone 3.

    discover (plan + search + save candidates)
      -> prefilter (cheap, code)          -> screen (LLM, batched)       -> shortlist (code: trust, score, MMR)
      -> full text for the SHORTLIST (find, download, extract; milestone 4, optional)
      -> final pick (code): papers with a readable full text first, abstract-only ones only fill gaps; a pick with
         only a title (no abstract, no free full text) gives its place to the next readable paper
      -> read (LLM, ONE call per paper for summary + claims + appraisal; a paper read for an earlier topic
         with the current prompt is reused, no call)
      -> synthesis (milestone 5, optional: analyse, quality, connect, gaps)
      -> save results -> load the report from the DB

FLOW_PIPELINE=true (8 Dec 2026, off): full text and reading run per paper (flow_pipeline.py): a paper certain to
be in the final pick is read as soon as its full text is in, while the others still download.

The report is always built by load() FROM THE DATABASE, also right after a run. So a fresh run and a
later `report <topic_id>` give exactly the same report, and rebuilding one costs no LLM calls.

Failures are collected as warnings instead of crashing: a failed source, a failed screening batch or
a failed summary still gives you a report, with the gap clearly stated.
"""

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from app.common.logging import get_logger
from app.common.progress import Progress, quiet
from app.common.tracing import annotate, span

from app.domain.errors import NotFoundError, NotReadyError, ProviderError
from app.domain.schemas import (AnalyzedPaper, Connection, DocumentInfo, EvidenceGaps, PaperDetail, PaperRecord,
                                PaperScreening, ReportPaper, ResearchPlan, ResearchReport,
                                SectionInfo,
                                SummarizedPaper, TopicIdeas, TopicSummary, TrustAssessment)
from app.repositories.analysis_repository import AnalysisRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import Paper, TopicPaper
from app.repositories.paper_repository import to_record
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository
from app.services.abstract_service import AbstractFill, AbstractFiller
from app.services.analysis_service import MIN_ABSTRACT_CHARS
from app.services.citations import apa, bibtex, in_text, unique_bibtex_keys
from app.services.discovery_service import DiscoveryService
from app.services.flow_pipeline import FlowRun
from app.services.fulltext_context import PaperText, paper_text
from app.services.fulltext_service import FullTextService
from app.services.index_service import IndexService
from app.services.prefilter import Ranking, SemanticRank, rank_for_screening
from app.services.screening_service import ScreeningService
from app.services.selection import (MIN_RELEVANCE, below_picks, full_text_stats, full_text_wanted, full_text_warning,
                                    prefer_full_text, replace_unreadable, score_paper, search_signals, select_best,
                                    selection_stats)
from app.services.study_type import checked_design, reconcile
from app.services.reading_service import PaperReader, topic_summary
from app.services.synthesis_service import SynthesisInput, SynthesisService
from app.services.trust import assess_trust, field_family

log = get_logger(__name__)


def readable_alone(paper: PaperRecord) -> bool:
    """Can the reader read this paper without its full text? Only from an abstract of at least MIN_ABSTRACT_CHARS
    characters (reading_service.prepare); shorter, the reading is 'title only', i.e. nothing."""
    return len((paper.abstract or "").strip()) >= MIN_ABSTRACT_CHARS


class ResearchService:
    def __init__(self, discovery: DiscoveryService, screener: ScreeningService, reader: PaperReader,
                 unit_of_work: UnitOfWork, *, prefilter_keep: int = 40, screen_first: int = 20,
                 screen_step: int = 20, select_max: int = 10, select_min: int = 5, fulltext_shortlist: int = 12,
                 fulltext: FullTextService | None = None, synthesis: SynthesisService | None = None,
                 indexer: IndexService | None = None, screen_enough_factor: int = 1, screen_min_yield: float = 0.0,
                 abstracts: AbstractFiller | None = None, semantic_rank: SemanticRank | None = None,
                 fulltext_pool_extra: int = 0, fulltext_swap_margin: float | None = None,
                 fulltext_keep_top_share: float = 0.0, index_early_grace_s: float = 120.0,
                 flow_pipeline: bool = False, flow_fetch_parallel: int = 3, flow_read_parallel: int = 2):
        self.discovery = discovery
        self.screener = screener
        self.reader = reader                     # summary + analysis of each paper, one call, stored per paper
        self.unit_of_work = unit_of_work
        self.fulltext = fulltext                 # None: summaries from abstracts only (as in milestone 3)
        self.synthesis = synthesis               # None: no claims, quality, connections or gaps (milestone 5)
        self.indexer = indexer                   # None: no passages for questions (step 7.6)
        self.abstracts = abstracts               # None: papers without an abstract are screened on the title
        self.prefilter_keep = prefilter_keep     # most papers that MAY be screened
        self.screen_first = screen_first         # papers screened in the first round
        self.screen_step = screen_step           # papers per extra round, if not enough were relevant
        self.select_max = select_max
        self.select_min = select_min
        self.fulltext_shortlist = fulltext_shortlist   # papers whose full text is tried before the final pick
        self.screen_enough_factor = screen_enough_factor   # stop screening at this many x the shortlist relevant
        self.screen_min_yield = screen_min_yield           # ...or when a later round's share relevant falls below
        self.semantic_rank = semantic_rank       # None: the word prefilter alone decides the cut and screening order
        # the final pick's full-text swap (selection.prefer_full_text); the defaults are the old rule
        self.fulltext_pool_extra = fulltext_pool_extra       # pool papers below the shortlist, looked up if useful
        self.fulltext_swap_margin = fulltext_swap_margin     # most score a swap may cost (None: no limit)
        self.fulltext_keep_top_share = fulltext_keep_top_share   # share of the final places never swapped
        # preparing for questions starts while the papers are read; after the save it gets this much longer
        self.index_early_grace_s = index_early_grace_s
        # flow pipeline (flow_pipeline.py): full text + reading per paper as each is ready, not stage by stage
        self.flow_pipeline = flow_pipeline
        self.flow_fetch_parallel = flow_fetch_parallel     # DOWNLOAD_MAX_PARALLEL
        self.flow_read_parallel = flow_read_parallel       # SUMMARY_MAX_PARALLEL

    @property
    def shortlist_size(self) -> int:
        """With full text on: more papers than we keep, so one without a readable full text can be swapped for
        one with. Without full text there is nothing to swap: the shortlist IS the selection."""
        return max(self.fulltext_shortlist, self.select_max) if self.fulltext is not None else self.select_max

    def sizes(self, papers: int | None = None) -> "RunSizes":
        """How many papers a run keeps at each stage, for `papers` final papers (the user's choice, e.g. 5-20).
        The defaults (10 papers) stay exactly as before; other counts scale the same margins: a shortlist
        `fulltext_shortlist - select_max` bigger (swap papers without full text), and at least 3 candidates
        per final paper kept for screening."""
        pool_extra = max(0, self.fulltext_pool_extra) if self.fulltext is not None else 0
        if not papers or papers == self.select_max:
            return RunSizes(self.select_max, self.shortlist_size, self.prefilter_keep, self.select_min,
                            pool=self.shortlist_size + pool_extra)
        extra = max(0, self.fulltext_shortlist - self.select_max) if self.fulltext is not None else 0
        return RunSizes(select_max=papers, shortlist=papers + extra,
                        prefilter_keep=max(self.prefilter_keep, papers * 3), select_min=min(self.select_min, papers),
                        pool=papers + extra + pool_extra)

    async def research(self, topic: str, user_id: int, progress: Progress | None = None, *,
                       index: bool = True, papers: int | None = None) -> ResearchReport:
        """index=False: don't prepare for questions here (background jobs queue a separate 'index' job, so
        slow embeddings can never time out a research and lose its saved report; the CLI keeps index=True)."""
        say = progress or quiet
        size = self.sizes(papers)                      # how many papers to pick, read and prepare (user's choice)
        timings: dict[str, float] = {}

        @contextmanager
        def stage(name: str, **attrs) -> Iterator[None]:
            """One step of the run: a span on the job's timeline (tracing.py) + its seconds in timings_s."""
            started = time.monotonic()
            with span(name, kind="stage", **attrs):
                yield
            timings[name] = round(time.monotonic() - started, 1)

        await say("planning and searching the academic sources...")
        with stage("discovery"):
            found = await self.discovery.discover(topic, user_id, say=say)
            annotate(papers=found.unique_papers)
        plan, brief = found.plan, found.plan.research_brief
        warnings = list(found.errors)
        await say(f"found {found.unique_papers} unique papers in {timings['discovery']}s")

        # prefilter returns Candidate objects; remember each one's database id by object identity
        id_of = {id(c): paper_id for c, paper_id in zip(found.candidates, found.paper_ids)}
        with stage("ranking", candidates=len(found.candidates)):
            ranking = await self._rank(brief, found.candidates, plan.queries,
                                       size.prefilter_keep, say)
        kept = ranking.kept
        papers = [c.paper for c in kept]
        paper_ids = [id_of[id(c)] for c in kept]
        if self.abstracts is not None:
            with stage("abstracts", papers=len(papers)):
                filled = await self._fill_abstracts(papers, paper_ids, say)
        else:
            filled = await self._fill_abstracts(papers, paper_ids, say)

        with stage("screening", papers=len(papers)):
            screenings, attempted = await self._screen_adaptive(brief, papers, say, enough=size.shortlist,
                                                                protect=set(range(ranking.foundations)))
            annotate(screened=len(screenings))
        if len(screenings) < attempted:
            warnings.append(f"{attempted - len(screenings)} of {attempted} papers could not be screened")

        field = field_family(plan)
        with stage("selection"):
            signals = search_signals(kept, list(screenings), await screened_similarities(self.screener, brief,
                                                                                         papers, screenings))
            # the pool: the shortlist + a few papers just below it (same first places: the review limit stays the
            # shortlist's), which may only take a place with a readable full text (prefer_full_text)
            shortlist = select_best(papers, screenings, field, k_max=max(size.pool, size.shortlist),
                                    k_min=size.select_min, signals=signals, k_final=size.select_max,
                                    review_places=size.shortlist)
        warnings += shortlist.warnings
        pool = shortlist.picked
        picked = pool[:size.select_max]

        texts: dict[int, PaperText] = {}
        full_text_run: dict | None = None
        flow: FlowRun | None = None
        by_paper: dict[int, PaperText] = {}
        with_text: set[int] = set()
        looked_up: set[int] = set()
        swaps = 0
        if self.fulltext is not None and pool:
            margin, keep_top = self.fulltext_swap_margin, int(size.select_max * self.fulltext_keep_top_share)
            if self.flow_pipeline:           # per paper: certain picks are read while the others still download
                flow = FlowRun(self.fulltext, self.reader, pool, paper_ids, k=size.select_max, keep_top=keep_top,
                               fetch_parallel=self.flow_fetch_parallel, read_parallel=self.flow_read_parallel,
                               say=say, with_abstract={sp.index for sp in pool if readable_alone(sp.paper)})
                look_up = flow.look_up
            else:
                async def look_up(items):
                    return await self.fulltext.texts_for({paper_ids[sp.index]: sp.paper for sp in items})
            first = pool[:size.shortlist]
            await say(f"looking for free full texts of the best {len(first)} papers...")
            with stage("full text", papers=len(first)):
                by_paper = await look_up(first)
                looked_up = {sp.index for sp in first}
                more = full_text_wanted(pool, {sp.index for sp in first if paper_ids[sp.index] in by_paper},
                                        size.select_max, start=len(first), margin=margin, keep_top=keep_top)
                if more:     # only papers nearly as good as an abstract-only pick: each one is a lookup (time)
                    await say(f"looking for free full texts of {len(more)} more papers nearly as good...")
                    by_paper |= await look_up(more)
                    looked_up |= {sp.index for sp in more}
                annotate(looked_up=len(looked_up))
            if flow is not None:
                warnings += flow.warnings
            with_text = {sp.index for sp in pool if sp.index in looked_up and paper_ids[sp.index] in by_paper}
            final = prefer_full_text(pool, with_text, size.select_max, margin=margin, keep_top=keep_top)
            picked, swaps = final.picked, len(final.swaps)
            full_text_run = full_text_stats(final, pool, with_text, looked_up, size.select_max, margin, keep_top)

        # a pick with neither a full text nor an abstract has nothing to read: the next readable paper takes its
        # place (selection.replace_unreadable, 9 Dec 2026: a title-only paper sat at rank 8 of topic 8, empty)
        readable = with_text | {s.index for s in shortlist.considered if readable_alone(s.paper)}
        fixed = replace_unreadable(picked, below_picks(picked, pool, shortlist.considered), readable)
        picked, warnings = fixed.picked, warnings + fixed.warnings
        if fixed.replaced:
            fresh = [sw.taken for sw in fixed.replaced if sw.taken.index not in looked_up]
            if self.fulltext is not None and fresh:      # every pick gets its full-text lookup (read from it if free)
                by_paper |= await look_up(fresh)
                looked_up |= {sp.index for sp in fresh}
                with_text |= {sp.index for sp in fresh if paper_ids[sp.index] in by_paper}
            n = len(fixed.replaced)
            await say(f"{n} title-only paper{'s' if n > 1 else ''} (no abstract, no free full text) replaced by the "
                      f"next readable one{'s' if n > 1 else ''}")
            log.info("title-only picks replaced: %s", "; ".join(
                f"{sw.dropped.paper.title[:60]!r} -> {sw.taken.paper.title[:60]!r}" for sw in fixed.replaced))
        if self.fulltext is not None and pool:
            warnings += full_text_warning(picked, with_text)
            texts = {sp.index: by_paper[paper_ids[sp.index]] for sp in picked if paper_ids[sp.index] in by_paper}
            await say(f"full text for {len(texts)} of {len(picked)} selected papers"
                      + (f" ({swaps} swapped in for slightly better abstract-only ones)" if swaps else ""))

        # prepare the final papers for questions NOW, while they are read: it needs only their stored texts
        early = EarlyIndex(self.indexer, [paper_ids[sp.index] for sp in picked])
        if early.started:
            await say(f"preparing the {len(picked)} papers for questions at the same time...")
        try:
            await say(f"reading {len(picked)} selected papers (summary, claims and study quality)...")
            with stage("summaries", papers=len(picked)):
                jobs = {paper_ids[sp.index]: (sp.paper, texts.get(sp.index)) for sp in picked}
                read = await (flow.read(jobs) if flow is not None else self.reader.read(jobs))
                annotate(reused=len(read.reused))
            warnings += read.warnings
            # the reading belongs to the paper; why it is relevant HERE is this topic's screening reason (no LLM call)
            summaries = {sp.index: topic_summary(read.readings[paper_ids[sp.index]].summary, sp.screening.reason)
                         for sp in picked if paper_ids[sp.index] in read.readings}
            if read.reused:
                await say(f"{len(read.reused)} of {len(picked)} papers were already read for an earlier topic: reused")

            if self.synthesis is not None and picked:
                inputs = [SynthesisInput(
                    paper_id=paper_ids[sp.index], label=in_text(sp.paper), study_type=sp.screening.study_type,
                    paper=sp.paper, base_trust=sp.trust, text=texts.get(sp.index),
                    limitations=_limitations(summaries.get(sp.index))) for sp in picked]
                with stage("analysis", papers=len(inputs)):
                    await self.synthesis.run(found.topic_id, brief, field, inputs, progress=say)

            if index:
                await early.finish(None)                # the CLI: wait for it, then only what is left
                with stage("index"):
                    warnings += await self._index([paper_ids[sp.index] for sp in picked], say)

            with span("save results", kind="stage"):
                async with self.unit_of_work() as session:        # all results saved together, or nothing
                    topics = TopicRepository(session)
                    await topics.load_links(found.topic_id)       # one query; the saves below then need none
                    for i, s in screenings.items():
                        await topics.save_screening(found.topic_id, paper_ids[i], relevance=s.relevance,
                                                    reason=s.reason, study_type=s.study_type)
                    for rank, sp in enumerate(picked, start=1):
                        summary = summaries.get(sp.index)
                        await topics.save_selection(
                            found.topic_id, paper_ids[sp.index], rank=rank, score=sp.score, score_parts=sp.parts,
                            trust=sp.trust.model_dump(), summary=summary.model_dump(mode="json") if summary else None)
                    await topics.save_run(found.topic_id, plan=plan.model_dump(), run_stats={
                        "field_family": field,
                        "sources_used": found.sources_used,
                        "counts": {"found": found.unique_papers, "prefiltered": len(papers),
                                   "screened": len(screenings), "skipped": len(papers) - attempted,
                                   "shortlisted": len(shortlist.picked), "selected": len(picked),
                                   "full_text": len(texts), "readings_reused": len(read.reused),
                                   **({"no_abstract": filled.missing, "abstracts_stored": filled.from_db,
                                       "abstracts_pubmed": filled.fetched} if self.abstracts is not None else {}),
                                   **({f"abstracts_{filled.extra_source}": filled.fetched_extra}
                                      if filled.extra_source else {}),
                                   **({"title_only_replaced": len(fixed.replaced)} if fixed.replaced else {})},
                        "timings_s": timings,
                        "ranking": {"by": "words + brief similarity" if ranking.semantic else "words",
                                    "embedded": ranking.embedded,
                                    **({"error": ranking.error} if ranking.error else {})},
                        "warnings": warnings,
                        "selection": selection_stats(shortlist, picked),   # why each paper was (not) shortlisted
                        **({"full_text": full_text_run} if full_text_run is not None else {}),   # lookups + swaps
                        **({"title_only": {           # picks with nothing to read: replaced, or kept (warning)
                            "replaced": [{"dropped": sw.dropped.paper.title[:80], "taken": sw.taken.paper.title[:80]}
                                         for sw in fixed.replaced],
                            "kept": [p.paper.title[:80] for p in fixed.kept]}} if fixed.replaced or fixed.kept else {}),
                    })
            await say("saved")
            await early.finish(self.index_early_grace_s)    # results are SAVED: a slow embedding can't cost them
        finally:
            early.stop()                                    # a failed run: don't leave it running
            if flow is not None:
                flow.cancel()                               # ...nor its readings
        return await self.load(found.topic_id, user_id)

    async def analyze_topic(self, topic_id: int, user_id: int, *, refresh: bool = False,
                            progress: Progress | None = None, index: bool = True) -> ResearchReport:
        """Run milestone 5 for an EXISTING topic (e.g. researched before milestone 5, or after a prompt
        change with refresh=True). Uses stored full texts; analyses are reused where still valid."""
        if self.synthesis is None:
            raise RuntimeError("analysis is switched off (ANALYSIS_ENABLED=false)")
        report = await self.load(topic_id, user_id)
        texts = {}
        if self.fulltext is not None:
            texts = await self.fulltext.texts_for({p.paper_id: p.paper for p in report.papers})
        # the per-paper part: one reading call for each paper without a current stored reading (all with refresh).
        # Synthesis then reuses those analyses, so the refresh is done here and not again there.
        summaries: dict[int, SummarizedPaper] = {}
        if self.reader is not None:
            read = await self.reader.read({p.paper_id: (p.paper, texts.get(p.paper_id)) for p in report.papers},
                                          refresh=refresh)
            summaries = await self._save_topic_summaries(topic_id, report, read, only_missing=True)
            refresh = False
        inputs = [SynthesisInput(
            paper_id=p.paper_id, label=p.in_text, study_type=p.study_type, paper=p.paper,
            base_trust=p.base_trust or p.trust, text=texts.get(p.paper_id),
            limitations=_limitations(summaries.get(p.paper_id, p.summary)))
            for p in report.papers]
        await self.synthesis.run(topic_id, report.plan.research_brief, report.field_family, inputs,
                                 refresh=refresh, progress=progress)
        if index:
            await self._index([p.paper_id for p in report.papers], progress or quiet)
        return await self.load(topic_id, user_id)

    async def resummarize(self, topic_id: int, user_id: int, progress: Progress | None = None
                          ) -> tuple[ResearchReport, list[str]]:
        """Write the summaries of an EXISTING topic's selected papers again from their CURRENT stored text (e.g.
        after an extraction fix or a bigger budget), without searching, screening or ranking again. A paper whose
        new summary fails keeps its old one. Returns (report, warnings)."""
        say = progress or quiet
        report = await self.load(topic_id, user_id)
        papers = {p.paper_id: p.paper for p in report.papers}
        texts = await self.fulltext.texts_for(papers) if self.fulltext is not None and papers else {}
        await say(f"reading {len(papers)} papers again ({len(texts)} from full text)...")
        # ONE call per paper gives the summary AND the analysis: both are stored (paper_analyses) for every topic
        read = await self.reader.read({pid: (paper, texts.get(pid)) for pid, paper in papers.items()}, refresh=True)
        summaries = await self._save_topic_summaries(topic_id, report, read, only=_fresh(read))   # failed: keeps old
        await say(f"saved {len(summaries)} of {len(papers)} summaries")
        return await self.load(topic_id, user_id), read.warnings

    async def _save_topic_summaries(self, topic_id: int, report: ResearchReport, read, *, only_missing: bool = False,
                                    only: set[int] | None = None) -> dict[int, SummarizedPaper]:
        """Save the readings' summaries as this topic's paper summaries (why_relevant = the topic's screening
        reason). only_missing: a fresh reading, or a paper that has no summary in this topic yet. Returns them."""
        fresh = _fresh(read)
        out: dict[int, SummarizedPaper] = {}
        for p in report.papers:
            reading = read.readings.get(p.paper_id)
            if reading is None or (only is not None and p.paper_id not in only):
                continue
            if only_missing and p.summary is not None and p.paper_id not in fresh:
                continue
            summary = topic_summary(reading.summary, p.relevance_reason)
            if summary is not None and summary.summary is not None:
                out[p.paper_id] = summary
        if out:
            async with self.unit_of_work() as session:
                topics = TopicRepository(session)
                for paper_id, summary in out.items():
                    await topics.save_summary(topic_id, paper_id, summary.model_dump(mode="json"))
        return out

    async def prepare(self, topic_id: int, user_id: int, progress: Progress | None = None,
                      time_budget_s: float | None = None) -> "PrepareOutcome":
        """Prepare a topic's papers for questions as part of a run. Never raises: says whether it finished,
        and if not, why and how long the embedding API asked to wait (the job then continues it later).
        Resumable: papers already embedded are skipped, so a later try only does what is missing."""
        if self.indexer is None:
            return PrepareOutcome(done=True)
        report = await self.load(topic_id, user_id)
        work = self.indexer.index([p.paper_id for p in report.papers], progress=progress)
        try:
            result = await (asyncio.wait_for(work, time_budget_s) if time_budget_s else work)
        except TimeoutError:
            return PrepareOutcome(done=False, reason="this run's time is up")
        if result.failed:
            return PrepareOutcome(done=False, reason=result.failed[0], retry_after=result.retry_after)
        return PrepareOutcome(done=True)

    async def _index(self, paper_ids: list[int], say: Progress) -> list[str]:
        """Prepare the selected papers for questions (7.6). Never fails a research: problems become warnings."""
        if self.indexer is None or not paper_ids:
            return []
        result = await self.indexer.index(paper_ids, progress=say)
        return [f"not ready for questions: {f}" for f in result.failed]

    async def add_paper(self, topic_id: int, user_id: int, paper_id: int, progress: Progress | None = None
                        ) -> list[str]:
        """Give ONE more paper (the user's uploaded PDF) everything a searched paper gets, with the SAME steps:
        screened against the topic's question (relevance, study type), trust + score, a summary and an
        analysis (claims, study quality) from its full text, then ranked after the topic's papers. If the
        topic was analysed, connections and gaps are redone WITH it (the other papers' analyses are reused).
        Already ranked: nothing to do. Returns warnings; raises only if the paper can't be screened."""
        say = progress or quiet
        async with self.unit_of_work() as session:
            topics = TopicRepository(session)
            topic = await topics.get(topic_id)
            if topic is None or topic.user_id != user_id:
                raise NotFoundError(f"topic {topic_id} does not exist")
            if topic.plan is None or topic.run_stats is None:
                raise NotReadyError(f"topic {topic_id} has no research results yet")
            link = await session.get(TopicPaper, (topic_id, paper_id))
            if link is None:
                raise NotFoundError(f"paper {paper_id} is not in topic {topic_id}")
            if link.rank is not None:
                return []
            paper = await session.get(Paper, paper_id)
            record = to_record(paper)
            brief = ResearchPlan.model_validate(topic.plan).research_brief
            field = topic.run_stats["field_family"]
            documents = DocumentRepository(session)
            usable = [d for d in await documents.for_paper(paper_id) if d.status == "extracted"]
            sections = [(x.kind, x.title, x.text) for x in await documents.sections(usable[0].id)] if usable else []
        text = paper_text(sections) if sections else None
        warnings: list[str] = []

        await say("rating it like the other papers: relevance and study type...")
        screened = await self.screener.screen(brief, [record])
        if 0 not in screened:
            raise RuntimeError("the LLM could not screen this paper (try again later)")
        screening = with_official_type(screened[0], record)
        trust = assess_trust(record, screening.study_type, field)
        score, parts = score_paper(record, screening, trust)

        await say("reading it: summary, claims and study quality...")
        read = await self.reader.read({paper_id: (record, text)})
        warnings += read.warnings
        reading = read.readings.get(paper_id)
        summary = topic_summary(reading.summary, screening.reason) if reading else None

        async with self.unit_of_work() as session:             # saved BEFORE the analysis: it's usable now
            topics = TopicRepository(session)
            # The rank is picked HERE, under the topic's lock, not before the LLM steps above: two uploads running
            # at once both read the same last rank there and both became #11 (11 Dec 2026).
            next_rank = await topics.next_rank(topic_id)
            if (await session.get(TopicPaper, (topic_id, paper_id))).rank is not None:
                return warnings                                # the same paper was added meanwhile (uploaded twice)
            await topics.save_screening(topic_id, paper_id, relevance=screening.relevance, reason=screening.reason,
                                        study_type=screening.study_type)
            await topics.save_selection(topic_id, paper_id, rank=next_rank, score=score, score_parts=parts,
                                        trust=trust.model_dump(),
                                        summary=summary.model_dump(mode="json") if summary else None)
        await say(f"added as paper #{next_rank} (relevance {screening.relevance}/10)")

        if self.synthesis is not None:            # the reading above is stored: no second LLM call here
            await say("rating its study quality...")
            one = SynthesisInput(paper_id=paper_id, label=in_text(record), study_type=screening.study_type,
                                 paper=record, base_trust=trust, text=text, limitations=_limitations(summary))
            _, analysis_warnings = await self.synthesis.analyse(topic_id, field, [one])
            warnings += analysis_warnings
            async with self.unit_of_work() as session:
                analysed_before = await TopicRepository(session).get_synthesis(topic_id) is not None
            if analysed_before:                                 # keep connections + gaps complete
                await self.analyze_topic(topic_id, user_id, progress=say, index=False)
        return warnings

    async def topics(self, user_id: int, limit: int = 50) -> list[TopicSummary]:
        """The user's topics for a list page (no LLM calls)."""
        async with self.unit_of_work() as session:
            return [TopicSummary(**row) for row in await TopicRepository(session).summaries(user_id, limit)]

    async def paper_detail(self, topic_id: int, rank: int, user_id: int | None = None) -> PaperDetail:
        """Everything known about the paper ranked `rank` in a topic (step 5.7). No LLM calls."""
        report = await self.load(topic_id, user_id)              # includes the ownership check
        paper = next((p for p in report.papers if p.rank == rank), None)
        if paper is None:
            raise NotFoundError(f"topic {topic_id} has no paper ranked {rank}")
        async with self.unit_of_work() as session:
            documents = DocumentRepository(session)
            usable = [d for d in await documents.for_paper(paper.paper_id) if d.status != "failed"] or \
                await documents.for_paper(paper.paper_id)        # a failed one still explains why
            document = None
            if usable:
                best = min(usable, key=lambda d: (d.status != "extracted", d.content_type != "application/xml"))
                sections = await documents.sections(best.id)
                document = DocumentInfo(
                    content_type=best.content_type, source_url=best.source_url, size_bytes=best.size_bytes,
                    page_count=best.page_count, status=best.status, error=best.error,
                    sections=[SectionInfo(kind=s.kind, title=s.title, characters=len(s.text)) for s in sections])
        return PaperDetail(
            topic_id=report.topic_id, topic=report.topic, field_family=report.field_family,
            n_papers=len(report.papers), paper=paper,
            connections=[c for c in report.connections if any(m.paper == paper.paper_id for m in c.members)],
            labels={p.paper_id: p.in_text for p in report.papers},
            ranks={p.paper_id: p.rank for p in report.papers}, document=document)

    async def _rank(self, brief: str, candidates: list, queries: list[str], keep: int, say: Progress) -> Ranking:
        """The candidates that may be screened, best first: word signals + similarity to the brief when the
        screener has an embedder (the gate's vectors: cached, reused by the gate), else the word prefilter."""
        options = self.semantic_rank
        similar = getattr(self.screener, "similarities", None) if getattr(self.screener, "embedder", None) else None
        if options is None or similar is None:
            return await rank_for_screening(candidates, queries, keep)
        await say(f"comparing up to {min(len(candidates), options.pool or len(candidates))} papers with the brief "
                  "(embeddings)...")
        ranking = await rank_for_screening(candidates, queries, keep, lambda papers: similar(brief, papers),
                                           pool=options.pool, weight=options.weight, timeout_s=options.timeout_s)
        if ranking.error:
            await say(f"embedding unavailable ({ranking.error}): kept the best {keep} by their words")
        return ranking

    async def _fill_abstracts(self, papers: list[PaperRecord], paper_ids: list[int], say: Progress) -> AbstractFill:
        """Missing abstracts from PubMed, then a second source (Semantic Scholar), or stored by an earlier run,
        before screening reads them. Never fails."""
        if self.abstracts is None:
            return AbstractFill()
        filled = await self.abstracts.fill(papers, paper_ids)
        if filled.missing:
            extra = (f", {filled.fetched_extra} from {filled.extra_source.replace('_', ' ')}"
                     if filled.extra_source else "")
            await say(f"{filled.missing} of {len(papers)} papers had no abstract: "
                      f"{filled.from_db + filled.fetched + filled.fetched_extra} filled in "
                      f"({filled.fetched} from PubMed{extra})")
        return filled

    async def _screen_adaptive(self, brief: str, papers: list[PaperRecord], say: Progress, *,
                               enough: int | None = None, protect: set[int] | None = None
                               ) -> tuple[dict[int, PaperScreening], int]:
        """
        Adaptive screening (stop early): screen the prefilter's best `screen_first` papers; if at least
        `shortlist_size` of them are relevant (>= MIN_RELEVANCE), stop. Otherwise screen the next
        `screen_step`, and so on. The prefilter already put the most promising papers first, so on a
        clear topic the rest are rarely needed. Saves ~50% of screening tokens there.
        Returns ({index in papers: screening}, how many papers were sent to the LLM).
        """
        return await screen_adaptive(self.screener, brief, papers, first=self.screen_first, step=self.screen_step,
                                     enough=(enough or self.shortlist_size) * self.screen_enough_factor,
                                     min_yield=self.screen_min_yield, say=say, protect=protect)

    async def load(self, topic_id: int, user_id: int | None = None) -> ResearchReport:
        """
        Rebuild a topic's report from the database. No LLM calls.
        With user_id: another user's topic looks exactly like a missing one ("does not exist"),
        so nobody can even find out which topic ids other users have.
        """
        async with self.unit_of_work() as session:
            topics = TopicRepository(session)
            topic = await topics.get(topic_id)
            if topic is None or (user_id is not None and topic.user_id != user_id):
                raise NotFoundError(f"topic {topic_id} does not exist")
            if topic.plan is None or topic.run_stats is None:
                raise NotReadyError(f"topic {topic_id} has no research results yet (still running, or it failed)")
            rows = await topics.selected(topic_id)
            analyses = await AnalysisRepository(session).get_many([paper.id for _, paper in rows])
            documents = DocumentRepository(session)
            files = await documents.upload_names(
                topic.user_id, [paper.id for _, paper in rows if paper.owner_user_id is not None])
            docs = await documents.paper_docs(topic.user_id, [paper.id for _, paper in rows])   # "View PDF"
            synthesis = await topics.get_synthesis(topic_id)

            records = [to_record(paper) for _, paper in rows]
            keys = unique_bibtex_keys(records)
            papers = []
            for (link, paper), record, key in zip(rows, records, keys):
                base = TrustAssessment.model_validate(link.trust)
                stored = analyses.get(paper.id)
                analyzed = AnalyzedPaper.model_validate(stored.analysis) if stored else None
                papers.append(ReportPaper(
                    rank=link.rank, paper_id=paper.id, paper=record,
                    relevance=link.relevance, relevance_reason=link.relevance_reason or "",
                    # the design label after the full-text check (study_type.checked_design), like the trust
                    study_type=checked_design(link.study_type or "other", record.pub_types, analyzed)[0],
                    trust=TrustAssessment.model_validate(link.adjusted_trust) if link.adjusted_trust else base,
                    base_trust=base, score=link.score, score_parts=link.score_parts or {},
                    summary=SummarizedPaper.model_validate(link.summary) if link.summary else None,
                    apa=apa(record), in_text=in_text(record), bibtex_key=key, bibtex=bibtex(record, key),
                    analysis=analyzed,
                    uploaded=paper.id in files, filename=files.get(paper.id),
                    document_id=docs.get(paper.id, (None, False))[0], pdf=docs.get(paper.id, (None, False))[1],
                ))
            stats = topic.run_stats
            return ResearchReport(
                topic_id=topic.id, topic=topic.query, created_at=topic.created_at,
                plan=ResearchPlan.model_validate(topic.plan), field_family=stats["field_family"],
                sources_used=stats["sources_used"], counts=stats["counts"], timings_s=stats["timings_s"],
                warnings=stats["warnings"], papers=papers,
                connections=[Connection.model_validate(c) for c in synthesis.connections] if synthesis else [],
                gaps=EvidenceGaps.model_validate(synthesis.gaps) if synthesis and synthesis.gaps else None,
                synthesis_flags=list(synthesis.flags) if synthesis else [],
                ideas=TopicIdeas.model_validate(synthesis.ideas) if synthesis and synthesis.ideas else None,
            )


@dataclass
class RunSizes:
    select_max: int          # papers in the final selection (read in full text where free, prepared for chat)
    shortlist: int           # best papers whose full text is tried before the final pick
    prefilter_keep: int      # candidates that may be screened by the LLM
    select_min: int          # fewer relevant than this -> relax the gate + warn
    pool: int = 0            # shortlist + the papers just below it, looked up only if one could still be swapped
                             # in (screening still aims at `shortlist`: the pool costs lookups, never LLM calls)


@dataclass
class PrepareOutcome:
    done: bool
    reason: str = ""                     # why it stopped (when not done)
    retry_after: float | None = None     # seconds the embedding API asked to wait


async def screen_adaptive(screener: ScreeningService, brief: str, papers: list[PaperRecord], *, first: int,
                          step: int, enough: int, min_yield: float = 0.0, say: Progress | None = None,
                          protect: set[int] | None = None) -> tuple[dict[int, PaperScreening], int]:
    """The adaptive screening loop (shared by the pipeline and the search-recall eval).
    Stops when `enough` papers are relevant, or when a round AFTER the first found fewer than `min_yield`
    (a share) of its papers relevant: the prefilter ranks best first, so a thin round means the rest is thinner.
    Measured (30 Nov 2026, search-recall trace, saved LLM verdicts): with enough = 1x the shortlist, the
    creatine run stopped after 20 papers with 17 relevant and only 6 of the 29 gold studies screened ("marked
    relevant" stuck at 0.207); the papers ranked 21-60 were still 55-75% relevant (gold 6-14 of 29). On
    triceps the share fell to 2 of 10 after 40 papers and 0 of 20 after that: the yield stop ends it there.
    `protect`: indexes in `papers` the embedding gate may not exclude (Ranking.foundations)."""
    say = say or quiet
    protect = protect or set()
    results: dict[int, PaperScreening] = {}
    start = 0
    while start < len(papers):
        end = min(start + (first if start == 0 else step), len(papers))
        await say(f"screening papers {start + 1}-{end} of {len(papers)} with the LLM...")
        found = await screener.screen(brief, papers[start:end], {i - start for i in protect if start <= i < end})
        for i, s in found.items():                                  # batch index -> index in papers
            results[start + i] = with_official_type(s, papers[start + i])
        later_round, start = start > 0, end
        relevant = sum(s.relevance >= MIN_RELEVANCE for s in results.values())
        if relevant >= enough:
            if start < len(papers):
                await say(f"{relevant} relevant papers already: skipped screening the other {len(papers) - start}")
            break
        new = sum(s.relevance >= MIN_RELEVANCE for s in found.values())
        if later_round and found and new < min_yield * len(found):     # a failed batch (no verdicts) never stops it
            if start < len(papers):
                await say(f"only {new} of {len(found)} papers in the last round were relevant: "
                          f"skipped screening the other {len(papers) - start}")
            break
    return results, start


async def screened_similarities(screener, brief: str, papers: list[PaperRecord],
                                screenings: dict[int, PaperScreening]) -> dict[int, float] | None:
    """{index: similarity to the brief} of the screened papers, for the selection's tie-breaking (1 Dec 2026).
    The screening gate embedded every one of them already, so these are cache hits (no API call). None when the
    screener has no embedder or the embedding fails: the selection then scores without it."""
    similar = getattr(screener, "similarities", None) if getattr(screener, "embedder", None) else None
    if similar is None or not screenings:
        return None
    order = sorted(screenings)
    try:
        return dict(zip(order, await similar(brief, [papers[i] for i in order])))
    except (ProviderError, RuntimeError) as e:          # a tie-breaker, never a failure
        log.warning("similarities for the selection unavailable: %s", e)
        return None


def with_official_type(screening: PaperScreening, paper: PaperRecord) -> PaperScreening:
    """The screening with its study type checked against the paper's official index tags."""
    study_type, note = reconcile(screening.study_type, paper.pub_types)
    if note is None:
        return screening
    return screening.model_copy(update={"study_type": study_type, "reason": f"{screening.reason} [{note}]"})


def _fresh(read) -> set[int]:
    """paper_ids READ in this call (not reused from paper_analyses, not an old reading kept after a failed call)."""
    return set(read.readings) - read.reused - read.failed


def _limitations(summary: SummarizedPaper | None) -> list[str]:
    """Limitations the authors stated, from a paper's summary (step 4.5), if any."""
    return list(summary.summary.limitations) if summary and summary.summary else []


class EarlyIndex:
    """Preparing a run's papers for questions WHILE they are read (3 Dec 2026). Job 2964 spent 22 s of 102 s
    preparing AFTER everything else, though it needs only the stored texts (full texts and abstracts are saved by
    then), and embedding runs in a thread on the CPU while reading waits on the LLM over the network.
    The job's own "prepare for questions" step still runs afterwards: it skips what is done (IndexService keeps
    each paper's version) and does whatever this didn't finish, with its own time budget and follow-up jobs."""

    def __init__(self, indexer: IndexService | None, paper_ids: list[int]):
        self.task: asyncio.Task | None = None
        if indexer is not None and paper_ids:
            self.task = asyncio.create_task(self._run(indexer, paper_ids))

    @property
    def started(self) -> bool:
        return self.task is not None

    @staticmethod
    async def _run(indexer: IndexService, paper_ids: list[int]):
        with span("prepare for questions (early)", papers=len(paper_ids)):
            return await indexer.index(paper_ids)        # quiet: its progress lines would mix with the reading's

    async def finish(self, grace_s: float | None) -> None:
        """Wait for it up to grace_s seconds (None: until done), then stop it. Never raises: what it saved stays
        saved, the rest is the job's prepare step's."""
        if self.task is None:
            return
        done, _ = await asyncio.wait({self.task}, timeout=grace_s)
        if not done:
            log.info("early preparing still running after %ss: the prepare step continues it", grace_s)
            self.stop()
            await asyncio.wait({self.task})
        if not self.task.cancelled() and self.task.exception() is not None:
            log.warning("early preparing for questions failed: %s", self.task.exception())

    def stop(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
