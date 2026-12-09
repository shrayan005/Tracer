"""
Discovery: topic -> plan -> search every chosen source with every query (in parallel)
-> [citation chasing: follow the references and citations of the best papers found (snowball.py)]
-> merge duplicates -> save papers -> link them to the topic.

Business rules that live here:
  - which sources to use for which field
  - each source has its OWN limit of searches in flight (a slow source only delays itself)
  - each search has a time budget; slower ones are cancelled and reported
  - the whole search phase has a deadline; whatever finished by then is used
  - a failing source is reported, never fatal (other sources still count)
  - candidates are sorted so the most-found, most-cited papers come first
  - no extra keyword rounds: a search agent (reworded queries, up to 2 rounds) was removed on 8 Dec 2026,
    when the 6 dev recall cases found the same gold with and without it (0.61 / 0.61): citation chasing
    already finds what the reworded queries used to catch

Measured before these rules (topic "thyroid", Europe PMC having a slow day): 82 s in total.
One shared semaphore let slow Europe PMC calls (up to 56 s) and Semantic Scholar calls waiting
for their own lock hold the slots, so fast OpenAlex queries queued behind them.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field

from app.common.logging import get_logger
from app.common.progress import Progress, quiet
from app.common.tracing import annotate, slot, span
from app.domain.errors import SourceError
from app.domain.schemas import Candidate, DiscoveryResult, PaperRecord, ResearchPlan
from app.integrations.sources.base import SourceClient
from app.repositories.paper_repository import PaperRepository
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository
from app.services.dedupe import merge_records
from app.services.planning_service import PlanningService
from app.services.snowball import CitationChaser, core_term, exclusion_keys

log = get_logger(__name__)

# How many searches each source may run at the same time.
# arXiv and Semantic Scholar allow ~1 request at a time (their clients also space calls).
PARALLEL_PER_SOURCE = {"openalex": 4, "europepmc": 3, "semantic_scholar": 1, "arxiv": 1,
                       "pubmed": 2}   # pubmed: 2 requests a search, NCBI allows 3 a second (shared limiter)
DEFAULT_PARALLEL = 2       # for any source not listed above


@dataclass
class SearchOutcome:
    """Plan + search results before anything is saved."""
    plan: ResearchPlan
    sources: list[str]
    records: list[PaperRecord]          # raw results (one per source x query hit)
    candidates: list[Candidate]         # merged and sorted
    errors: list[str]
    snowball: dict = field(default_factory=dict)             # citation chasing: seeds, new papers, requests

    @property
    def queries(self) -> list[str]:
        """Every query that was run (the prefilter ranks by all of them)."""
        return self.plan.queries


class DiscoveryService:
    def __init__(self, sources: dict[str, SourceClient], planner: PlanningService,
                 unit_of_work: UnitOfWork, results_per_query: int = 15,
                 search_timeout_s: float = 20.0, total_budget_s: float = 30.0,
                 chaser: CitationChaser | None = None):
        self.sources = sources            # {"openalex": OpenAlexClient(...), ...}
        self.planner = planner
        self.unit_of_work = unit_of_work  # opens ONE database transaction
        self.results_per_query = results_per_query
        self.search_timeout_s = search_timeout_s   # time budget for ONE search (one source, one query)
        self.total_budget_s = total_budget_s       # time budget for the WHOLE search phase
        self.chaser = chaser                       # None = no citation chasing

    async def search_only(self, topic: str, plan: ResearchPlan | None = None, say: Progress | None = None,
                          exclude_seeds: list[PaperRecord] | None = None) -> SearchOutcome:
        """Plan and search, WITHOUT saving anything (the search-recall eval runs this live).
        A given `plan` is reused instead of asking the planner (evals: same queries every run).
        `exclude_seeds`: papers citation chasing must not start from (the eval's gold-source reviews)."""
        plan = plan or await self.planner.plan(topic)
        source_names = self.choose_sources(plan)
        log.info("plan: field=%s sources=%s queries=%s", plan.field, source_names, plan.queries)
        with span("search", sources=len(source_names), queries=len(plan.queries)):
            records, errors = await self._search_all(source_names, plan.queries)
        outcome = SearchOutcome(plan, source_names, records, sort_candidates(merge_records(records)), errors)
        if self.chaser is not None and "openalex" in self.sources:
            with span("citation chasing"):
                await self._chase(outcome, exclusion_keys(exclude_seeds or []), say or quiet)
        return outcome

    async def _chase(self, outcome: SearchOutcome, exclude: set[str], say: Progress) -> None:
        """Citation chasing after the keyword search; a failure only skips it (updates `outcome`)."""
        core = core_term(outcome.queries)
        try:
            found = await asyncio.wait_for(self.chaser.chase(outcome.candidates, outcome.queries, core, exclude),
                                           timeout=self.total_budget_s)
        except TimeoutError:
            outcome.errors.append(f"citations: skipped after {self.total_budget_s:.0f}s")
            return
        outcome.errors += found.errors
        outcome.records += found.records
        before = len(outcome.candidates)
        outcome.candidates = sort_candidates(merge_records(outcome.records))
        outcome.snowball = {"seeds": len(found.seeds), "links": len(found.records),
                            "new_papers": len(outcome.candidates) - before, "requests": found.requests}
        await say(f"citations: {len(found.seeds)} best papers' references and citing papers, "
                  f"+{len(outcome.candidates) - before} new papers")

    async def discover(self, topic: str, user_id: int, say: Progress | None = None) -> DiscoveryResult:
        """Plan, search and save a new topic owned by `user_id`."""
        found = await self.search_only(topic, say=say)
        plan, source_names, records, candidates, errors = (found.plan, found.sources, found.records,
                                                           found.candidates, found.errors)

        with span("save candidates", papers=len(candidates)):
            topic_id, paper_ids = await self._save(topic, user_id, plan, candidates)

        return DiscoveryResult(
            topic_id=topic_id, plan=plan, sources_used=source_names, raw_results=len(records),
            unique_papers=len(candidates), per_source=dict(Counter(r.source for r in records)),
            errors=errors, candidates=candidates, paper_ids=paper_ids,
        )

    async def _save(self, topic: str, user_id: int, plan: ResearchPlan, candidates: list) -> tuple[int, list[int]]:
        """A new topic + its candidate papers, saved together (or nothing)."""
        async with self.unit_of_work() as session:
            topics, papers = TopicRepository(session), PaperRepository(session)
            topic_row = await topics.create(topic, user_id=user_id, field=plan.field,
                                            clarified_query=plan.research_brief)
            paper_ids = []
            for candidate in candidates:
                paper = await papers.upsert_from_record(candidate.paper)
                await topics.link_paper(topic_row.id, paper.id,
                                        [f.model_dump() for f in candidate.found_by])
                paper_ids.append(paper.id)        # later steps save results per paper id
            topic_id = topic_row.id
        return topic_id, paper_ids

    def choose_sources(self, plan: ResearchPlan) -> list[str]:
        """OpenAlex and Semantic Scholar for everything; Europe PMC, PubMed / arXiv only when the field fits."""
        wanted = ["openalex", "semantic_scholar"]
        if plan.is_biomedical:
            wanted += ["europepmc", "pubmed"]
        if plan.is_cs_math_physics:
            wanted.append("arxiv")
        return [name for name in wanted if name in self.sources]   # only sources that are configured

    async def _search_all(self, source_names: list[str],
                          queries: list[str]) -> tuple[list[PaperRecord], list[str]]:
        # Fix A: one semaphore PER SOURCE (not one shared by all), so a slow or rate-limited
        # source only queues its own searches and never blocks the fast ones.
        semaphores = {name: asyncio.Semaphore(PARALLEL_PER_SOURCE.get(name, DEFAULT_PARALLEL))
                      for name in source_names}

        async def run(name: str, query: str) -> tuple[list[PaperRecord], str | None]:
            async with slot(semaphores[name], f"{name} slot"):   # wait for a free slot of THIS source
                try:
                    # Fix B: a time budget for this one search. The clock starts only after we got
                    # a slot, so waiting in line doesn't count. Too slow -> cancelled and reported.
                    with span(f"search {name}", source=name, query=query):
                        found = await asyncio.wait_for(self.sources[name].search(query, self.results_per_query),
                                                       timeout=self.search_timeout_s)
                        annotate(papers=len(found))
                    return found, None
                except TimeoutError:
                    log.warning("search timed out: %s / %r after %.0fs", name, query, self.search_timeout_s)
                    return [], f"{name} / '{query}': timed out after {self.search_timeout_s:.0f}s"
                except SourceError as e:                   # one failure must not stop the others
                    log.warning("search failed: %s", e)
                    return [], f"{name} / '{query}': {e}"

        # Start every search as a Task (they all run concurrently) and remember which is which.
        tasks = {asyncio.create_task(run(name, query)): (name, query)
                 for name in source_names for query in queries}

        # Fix C: an overall deadline for the whole search phase. A rate-limited source runs its
        # searches one after another, so per-search budgets alone can still add up (measured:
        # Semantic Scholar 6 x ~13 s = 80 s). After the deadline we keep what finished and cancel the rest.
        done, pending = await asyncio.wait(tasks, timeout=self.total_budget_s)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)   # let cancelled tasks clean up (release locks)

        records, errors = [], []
        for task in done:
            found, error = task.result()
            records.extend(found)
            if error:
                errors.append(error)
        for task in pending:
            name, query = tasks[task]
            errors.append(f"{name} / '{query}': skipped, overall search budget of {self.total_budget_s:.0f}s reached")
        if pending:
            log.warning("search budget reached: %d searches skipped", len(pending))
        return records, errors


def sort_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Temporary ordering until real ranking (milestone 3): found by more queries/sources, then citations."""
    return sorted(candidates, key=lambda c: (len(c.found_by), c.paper.citation_count or 0), reverse=True)
