"""
Research ideas: what new studies the topic's papers point to, and how to do each one.

    1 evidence   CODE   numbered evidence list: gaps, shared limitations, disagreements, single-study results,
                        the authors' own future-work sentences (idea_evidence.py)
    2 propose    LLM    ONE call: up to N ideas, each must cite evidence ids (purpose "ideas")
    3 check      CODE   unknown ids removed (no valid id left: dropped); numbers in "why" must be in the evidence;
                        the kind must fit the evidence (kind_check); near-duplicates merged (local embeddings)
    4 similar    CODE   OpenAlex search per idea; a local cross-encoder scores each found paper against the idea
                        (bi-encoder cosine could not tell "same topic" from "same study": config.ideas_possibly_done)
    5 guide      CODE   how to do it: design steps, counted facts, checklist, sample size (idea_guide.py)
    6 save              topic_syntheses.ideas (+ the raw LLM answer, keyed by its exact prompt: an unchanged
                        evidence list reuses it, and every code check runs again)

The rule as everywhere in Tracer: the LLM proposes, code checks. Only step 2 calls an LLM, and only when the
user asks (a button), so research runs cost nothing extra.
"""

import asyncio
import re
from datetime import datetime, timezone

from app.common.logging import get_logger
from app.common.progress import Progress, quiet
from app.common.tracing import span
from app.domain.errors import NotReadyError, SourceError
from app.domain.ideas import EvidenceItem, IdeaDraft, IdeaDrafts, ResearchIdea, SimilarWork, TopicIdeas
from app.domain.reports import ReportPaper, ResearchReport
from app.integrations.llm.gateway import LlmGateway, cache_key
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.topic_repository import TopicRepository
from app.services.gap_service import _mostly_people, paper_facts, profile
from app.services.grounding import numbers_missing
from app.services.idea_evidence import FUTURE_SECTIONS, build_evidence, future_sentences, render_evidence
from app.services.idea_guide import build_guide

log = get_logger(__name__)
IDEAS_VERSION = "ideas-2"     # 9 Dec 2026: kind/design checks, time series + policy analysis designs
LLM_CACHE = "llm_cache"
DUPLICATE = 0.92          # two ideas this similar (local embeddings, title + question) are the same idea

PROMPT = """You suggest new research studies that would move a field forward.
Research brief: {brief}
Field: {field}. The topic has {n} selected papers.

Everything below was found by code in those papers. Each item has an id in [brackets].

{evidence}

Propose up to {max_ideas} new studies. Rules:
- Each study must build on items above: list their ids in based_on (e.g. ["C1", "G2"]). Never invent ids.
- Prefer studies that combine items of different kinds (e.g. a disagreement AND a gap), and that settle a
  disagreement, repeat a result only one paper reports, or fill a counted gap. Do not propose two studies that
  answer the same question.
- "why" explains which items make the study needed. Use only numbers that appear in the items.
- Do NOT write method steps, sample sizes or durations: code adds a guide with those from the papers' facts.
- Pick the design that best answers the question for this field (a benchmark for computer science, a time
  series or policy analysis for economics, trade and policy questions, a systematic review or meta-analysis
  only when there are enough studies to pool).
- Results only one paper reports [R] are about DIFFERENT questions: never pool them with each other. Pooling
  (kind pool_evidence, a meta-analysis) needs a question several papers answer: an agreement [A] or a
  disagreement [C].
- Use kind resolve_disagreement only for a disagreement [C].
- Spread the studies over the evidence: where there are results only one paper reports [R] or the authors'
  own future-work suggestions [F], at least one study should build on them.
- search_query: 4-8 keywords someone would type to find a paper that already did this exact study.
Aim for {max_ideas} studies."""


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))       # both vectors are normalised by the embedder


def check_ideas(drafts: list[IdeaDraft], evidence: list[EvidenceItem], evidence_text: str,
                max_ideas: int) -> tuple[list[IdeaDraft], list[str]]:
    """Code's checks on the LLM's ideas: real evidence ids, no invented numbers in the reasons.
    Returns (kept ideas, flags)."""
    kinds = {e.id: e.kind for e in evidence}
    known = set(kinds)
    kept, flags = [], []
    for idea in drafts:
        ids = []
        for raw in idea.based_on:
            eid = raw.strip().strip("[]").upper()
            if eid in known and eid not in ids:
                ids.append(eid)
        unknown = [x for x in idea.based_on if x.strip().strip("[]").upper() not in known]
        if not ids:
            flags.append(f"idea dropped (cites no real evidence: {', '.join(idea.based_on)}): {idea.title[:80]}")
            continue
        if invented := numbers_missing([idea.why], evidence_text):
            flags.append(f"idea dropped (its reason uses numbers not in the evidence: {', '.join(invented)}): "
                         f"{idea.title[:80]}")
            continue
        if unknown:
            flags.append(f"unknown evidence ids removed from \"{idea.title[:60]}\": {', '.join(unknown)}")
        update, kind_flags = kind_check(idea, ids, kinds)
        flags += kind_flags
        kept.append(idea.model_copy(update={"based_on": ids} | update))
    return kept[:max_ideas], flags


def kind_check(idea: IdeaDraft, ids: list[str], kinds: dict[str, str]) -> tuple[dict, list[str]]:
    """Does the idea's kind fit the evidence it cites? (9 Dec 2026, topic 7: a "resolve the disagreement" idea
    cited two results that both said GDP raises exports, and a review "pooled" three single-study results about
    GDP, exports and medicine prices.) Pooling may cite an agreement [A] or a disagreement [C] (topic 8: three
    agreeing estimates are a sound meta-analysis); settling a disagreement needs a [C].
    Returns (fields to change, flags): the idea is kept, the change is shown."""
    cited = [kinds[i] for i in ids]
    update, flags = {}, []
    title = idea.title[:60]
    if idea.kind == "resolve_disagreement" and "disagreement" not in cited:
        update["kind"] = "new_question"
        flags.append(f"\"{title}\": kind changed to new question (it cites no disagreement [C] to resolve)")
    if "disagreement" in cited or "agreement" in cited:          # a question several papers answer: poolable
        return update, flags
    singles = [i for i, k in zip(ids, cited) if k == "single_study"]
    if (idea.kind == "pool_evidence" or idea.design == "meta_analysis") and len(singles) >= 2:
        flags.append(f"\"{title}\": {', '.join(singles)} are results only one paper each reports (different "
                     "questions), so they can't be pooled with each other")
    if idea.design == "meta_analysis":
        update["design"] = "systematic_review"
        # the title too (9 Dec 2026 sweep, remittances: "Meta-Analysis of Remittances..." under a systematic review)
        update["title"] = META_WORD.sub("Systematic Review", idea.title)
        flags.append(f"\"{title}\": design changed to systematic review (a meta-analysis needs a question several "
                     "papers here answer: an agreement [A] or a disagreement [C])")
    return update, flags


META_WORD = re.compile(r"meta[- ]analys[ie]s", re.IGNORECASE)
PEOPLE_DESIGNS = {"randomized_trial": "a randomised trial", "crossover_trial": "a crossover trial",
                  "cohort": "a cohort study"}
POOLING_DESIGNS = ("systematic_review", "meta_analysis")


def topic_check(idea: IdeaDraft, papers: list[ReportPaper]) -> tuple[dict, list[str]]:
    """Does the idea fit what the topic's papers are? Measured 9 Dec 2026 (8-topic sweep):
    - designs that recruit PEOPLE for topics with no participants: green roofs got "a long-term climatological
      assessment" as a randomised trial and cool roofs a crossover trial; the Indus Valley decline a cohort study.
    - pooling ideas where the papers already include reviews: vitamin D (a systematic review and a meta-analysis
      among its 10 papers) and HIIT (two meta-analyses) each got "a meta-analysis of ..." with no warning.
    Returns (fields to change, notes shown on the idea)."""
    facts = [paper_facts(p.in_text, p.study_type, p.analysis, []) for p in papers if p.analysis is not None]
    update, notes = {}, []
    if idea.design in PEOPLE_DESIGNS and facts and not _mostly_people(profile(facts)):
        new = "time_series" if idea.kind == "longer_study" else "other"
        update["design"] = new
        notes.append(f"Design changed from {PEOPLE_DESIGNS[idea.design]} to "
                     f"{'a time-series study' if new == 'time_series' else 'a study'}: most of the "
                     f"{len(facts)} papers here have no participants, so recruiting people doesn't fit.")
    if idea.kind == "pool_evidence" or idea.design in POOLING_DESIGNS:
        reviews = [p.in_text for p in papers if p.study_type in POOLING_DESIGNS]
        if reviews:
            what = "a systematic review or meta-analysis" if len(reviews) == 1 else \
                f"{len(reviews)} systematic reviews or meta-analyses"
            notes.append(f"The papers here already include {what} ({'; '.join(reviews)}): check whether "
                         f"{'it already pools' if len(reviews) == 1 else 'they already pool'} this question before "
                         "starting.")
    return update, notes


class IdeaService:
    def __init__(self, gateway: LlmGateway, unit_of_work, load, embedder=None, search=None, *, reranker=None,
                 max_ideas: int = 5, novelty_results: int = 10, similar_show: float = 2.0,
                 possibly_done: float = 7.0, max_tokens: int = 4000):
        self.gateway = gateway
        self.unit_of_work = unit_of_work
        self.load = load                      # research.load(topic_id, user_id) -> ResearchReport
        self.embedder = embedder              # local embedder (None: no duplicate merge)
        self.search = search                  # OpenAlex client (None: no novelty check)
        self.reranker = reranker              # local cross-encoder (None: no novelty check)
        self.max_ideas = max_ideas
        self.novelty_results = novelty_results
        self.similar_show = similar_show      # similar papers shown from this cross-encoder score up
        self.possibly_done = possibly_done    # ... and "possibly already done" from this one
        self.max_tokens = max_tokens

    # ---------- the whole run ----------

    async def generate(self, topic_id: int, user_id: int | None, progress: Progress | None = None, *,
                       refresh: bool = False) -> TopicIdeas:
        say = progress or quiet
        report = await self.load(topic_id, user_id)
        if report.gaps is None and not report.connections:
            raise NotReadyError(f"topic {topic_id} is not analysed yet: run the analysis first")
        async with self.unit_of_work() as session:
            previous = await TopicRepository(session).get_synthesis(topic_id)
        stored = previous.ideas if previous is not None and isinstance(previous.ideas, dict) else {}
        reuse = None if refresh else stored.get(LLM_CACHE)

        await say("collecting the evidence: gaps, disagreements, single-study results, authors' future work...")
        with span("ideas evidence"):
            future = await self.future_work([p.paper_id for p in report.papers])
            evidence = build_evidence(report, future)
        result, entry = await self.ideas_from(report, evidence, say, reuse=reuse)
        async with self.unit_of_work() as session:
            await TopicRepository(session).save_ideas(
                topic_id, result.model_dump(mode="json") | ({LLM_CACHE: entry} if entry else {}))
        await say(f"{len(result.ideas)} research ideas ready")
        return result

    async def ideas_from(self, report: ResearchReport, evidence: list[EvidenceItem], say: Progress = quiet, *,
                         reuse: dict | None = None, year_from: int | None = None
                         ) -> tuple[TopicIdeas, dict | None]:
        """Steps 2-5 for a given evidence list (the eval calls this with a cut-down topic). year_from: the
        similar-work search only looks at papers from that year on."""
        now = datetime.now(timezone.utc)
        if not evidence:
            return TopicIdeas(version=IDEAS_VERSION, created_at=now,
                              flags=["no evidence to build on: no gaps, disagreements or stated future work"]), None
        prompt = self.build_prompt(report.plan.research_brief, report.field_family, len(report.papers), evidence)
        messages = [{"role": "user", "content": prompt}]
        routed = self.gateway.providers_for("ideas")[0]
        key = cache_key(IDEAS_VERSION, routed.name, routed.model, messages, IdeaDrafts)
        flags: list[str] = []
        await say(f"proposing studies from {len(evidence)} evidence items...")
        with span("ideas propose"):
            if reuse and reuse.get("key") == key:
                drafts = IdeaDrafts.model_validate(reuse["output"])
                flags.append("same evidence as the last run: the proposals were reused (no LLM call)")
            else:                     # a failure fails the job: there is nothing to show without proposals
                drafts, _ = await self.gateway.complete_structured(messages, IdeaDrafts, purpose="ideas",
                                                                   max_tokens=self.max_tokens)
        entry = {"key": key, "output": drafts.model_dump(mode="json")}

        kept, dropped, check_flags = await self.checked(drafts, evidence, prompt)
        flags += check_flags

        await say(f"checking whether {len(kept)} studies were already done...")
        with span("ideas novelty", ideas=len(kept)):
            similar = await self.similar_work(kept, report, year_from=year_from)
        ideas = []
        for idea, found in zip(kept, similar):
            update, notes = topic_check(idea, report.papers)
            idea = idea.model_copy(update=update)
            guide = build_guide(idea, evidence, report.papers)
            idea_flags = notes + ([] if found is not None else ["similar-work search not run or failed"])
            matches = found or []
            ideas.append(ResearchIdea(**idea.model_dump(), guide=guide, similar=matches,
                                      possibly_done=any(m.similarity >= self.possibly_done and not m.in_topic
                                                        for m in matches),
                                      novelty_checked=found is not None, flags=idea_flags))
        # most grounded first: ideas that combine more KINDS of evidence
        kinds = {e.id: e.kind for e in evidence}
        ideas.sort(key=lambda i: (i.possibly_done, -len({kinds[x] for x in i.based_on})))
        return TopicIdeas(version=IDEAS_VERSION, created_at=now, evidence=evidence, ideas=ideas,
                          dropped=dropped, flags=flags), entry

    # ---------- pieces ----------

    def build_prompt(self, brief: str, field_family: str, n_papers: int, evidence: list[EvidenceItem], *,
                     max_ideas: int | None = None) -> str:
        """Step 2's prompt (the backtest eval builds it from time-frozen evidence, idea_backtest.py)."""
        return PROMPT.format(brief=brief, field=field_family.replace("_", " "), n=n_papers,
                             evidence=render_evidence(evidence), max_ideas=max_ideas or self.max_ideas)

    async def checked(self, drafts: IdeaDrafts, evidence: list[EvidenceItem], prompt: str, *,
                      max_ideas: int | None = None) -> tuple[list[IdeaDraft], int, list[str]]:
        """Step 3: code's checks + the near-duplicate merge. Returns (kept ideas, how many dropped, flags)."""
        kept, flags = check_ideas(drafts.ideas, evidence, prompt, max_ideas or self.max_ideas)
        dropped = len(drafts.ideas) - len(kept)
        kept, merged = await self.merge_duplicates(kept)
        if merged:
            flags.append(f"{merged} near-duplicate idea(s) merged")
        return kept, dropped + merged, flags

    async def future_work(self, paper_ids: list[int]) -> dict[int, list[str]]:
        """The authors' "future research should ..." sentences, from the discussion / conclusion passages."""
        async with self.unit_of_work() as session:
            texts = await ChunkRepository(session).texts_of_kinds(paper_ids, FUTURE_SECTIONS)
        found = {pid: future_sentences(texts[pid]) for pid in paper_ids if pid in texts}
        return {pid: s for pid, s in found.items() if s}

    async def merge_duplicates(self, ideas: list[IdeaDraft]) -> tuple[list[IdeaDraft], int]:
        if self.embedder is None or len(ideas) < 2:
            return ideas, 0
        try:
            vectors = await self.embedder.embed([f"{i.title}. {i.question}" for i in ideas], "document")
        except Exception as e:                       # merging is a nicety: never fail the run on it
            log.warning("research ideas: duplicate check skipped: %s", e)
            return ideas, 0
        kept, kept_vectors = [], []
        for idea, vector in zip(ideas, vectors):
            if all(_cosine(vector, v) < DUPLICATE for v in kept_vectors):
                kept.append(idea)
                kept_vectors.append(vector)
        return kept, len(ideas) - len(kept)

    async def similar_work(self, ideas: list[IdeaDraft], report: ResearchReport, *, year_from: int | None = None
                           ) -> list[list[SimilarWork] | None]:
        """Per idea: published papers that look like it (None: not checked). One OpenAlex search per idea."""
        if self.search is None or self.reranker is None or not ideas:
            return [None] * len(ideas)

        async def search(idea: IdeaDraft):
            kwargs = {"year_from": year_from} if year_from else {}
            return await self.search.search(idea.search_query, self.novelty_results, **kwargs)

        results = await asyncio.gather(*(search(i) for i in ideas), return_exceptions=True)
        topic_ids = {x for p in report.papers for x in (p.paper.doi, p.paper.openalex_id) if x}
        out: list[list[SimilarWork] | None] = []
        for idea, found in zip(ideas, results):
            if isinstance(found, BaseException):
                if not isinstance(found, SourceError):
                    log.warning("research ideas: similar-work search failed: %r", found)
                out.append(None)
                continue
            works = [w for w in found if w.title]
            if not works:
                out.append([])
                continue
            try:                      # the cross-encoder reads the question and ONE paper together
                scores = await self.reranker.scores(idea.question,
                                                    [f"{w.title}. {(w.abstract or '')[:1200]}" for w in works])
            except Exception as e:
                log.warning("research ideas: similar-work scoring failed: %s", e)
                out.append(None)
                continue
            scored = sorted(((round(s, 2), w) for s, w in zip(scores, works)), key=lambda x: -x[0])
            out.append([SimilarWork(title=w.title, year=w.year, doi=w.doi,
                                    url=(f"https://doi.org/{w.doi}" if w.doi else w.landing_url),
                                    similarity=s, in_topic=bool({w.doi, w.openalex_id} & topic_ids))
                        for s, w in scored[:3] if s >= self.similar_show])
        return out
