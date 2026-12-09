"""
Research ideas evals (4 Dec 2026). Input: the same researched topics as the draft eval (evals/gold/draft_topics.yaml).

    python -m app.evals run ideas            grounding: are the ideas built on real evidence? (1 LLM call per topic)
    python -m app.evals run ideas-retro      "time travel": do the ideas predict research that was done LATER?
                                             (3 LLM calls per topic: grounded ideas, an ungrounded baseline, judge)

ideas (nothing is saved: the stored ideas of a topic are not touched)
    ideas / dropped          how many the LLM proposed, how many code's checks removed
    kinds_per_idea           mean number of DIFFERENT evidence kinds an idea cites (gap, disagreement, ...)
    multi_kind               share of ideas citing 2+ kinds (the prompt asks for it)
    uses_single_or_future    share citing a single-study result [R] or an authors' future-work sentence [F]
    close_work               share with a "close published work" flag (cross-encoder >= IDEAS_POSSIBLY_DONE)
    sample_size              share of non-review ideas whose guide could compute a sample size (needs a d or g)

ideas-retro: the topic is cut to its papers published up to a CUTOFF year (the median year of its papers):
connections keep only those papers (2+ left, relation recomputed by code, the LLM's finding text dropped because
it was written from all papers), gaps are recounted by code, future work comes from the kept papers only. Ideas
are made from that, then OpenAlex is searched for papers published AFTER the cutoff; the local cross-encoder
picks the 3 closest per idea, and the JUDGE (a separate LLM, one call per topic) decides whether one of them
carried out essentially this study. A "hit" = yes: research the field went on to do.
Why a judge and not the cross-encoder's score: measured 4 Dec 2026, a real later meta-analysis of caffeine and
endurance scored only 4.5 for a "pool the caffeine studies" idea, while close-topic papers on other questions
scored 6-8, so no score threshold can decide it.
The baseline asks the same model for ideas from the research brief ALONE (no evidence list): if grounded ideas
are not hit more often, the evidence list is not helping. The judge sees both arms in one shuffled list (it
can't tell which is which). Every verdict is listed in the details: check the hits by eye.
"""

import random
import statistics

from pydantic import BaseModel, Field

from app.domain.analysis import Connection, EvidenceGaps
from app.domain.ideas import IdeaDrafts
from app.domain.reports import ResearchReport
from app.evals.cases import EvalCase
from app.evals.runner import Services, SuiteResult, suite
from app.services.connection_service import relation_of
from app.services.gap_service import find_gaps, paper_facts, profile, shared_limitations
from app.services.idea_evidence import build_evidence

REVIEWS = ("systematic_review", "meta_analysis", "benchmark", "qualitative")

BASELINE = """You suggest new research studies that would move a field forward.
Research brief: {brief}
Field: {field}.

Propose up to {max_ideas} new studies. Do NOT write method steps or sample sizes.
For based_on write ["none"]. search_query: 4-8 keywords someone would type to find a paper that already did
this exact study. Aim for {max_ideas} studies."""


async def _load(services: Services, case: EvalCase) -> ResearchReport:
    if services.ideas is None:
        raise ValueError("the ideas suites need the IdeaService (run them through `python -m app.evals run`)")
    try:
        report = await services.ideas.load(case.topic_id, services.user_id)
    except Exception as e:
        raise ValueError(f"ideas case '{case.name}' (topic {case.topic_id}): {e}") from None
    if report.gaps is None and not report.connections:
        raise ValueError(f"ideas case '{case.name}': topic {case.topic_id} is not analysed (run the analysis first)")
    return report


def _mean(values: list[float]) -> float:
    return round(statistics.mean(values), 3) if values else 0.0


@suite("ideas")
async def ideas(cases: list[EvalCase], services: Services) -> SuiteResult:
    rows, details = [], []
    proposed = dropped = 0
    for case in cases:
        report = await _load(services, case)
        evidence = build_evidence(report, await services.ideas.future_work([p.paper_id for p in report.papers]))
        result, _ = await services.ideas.ideas_from(report, evidence)
        kinds = {e.id: e.kind for e in evidence}
        proposed += len(result.ideas) + result.dropped
        dropped += result.dropped
        details.append(f"{case.name}: {len(evidence)} evidence items "
                       f"({', '.join(sorted({e.kind for e in evidence}))}), {len(result.ideas)} ideas, "
                       f"{result.dropped} dropped")
        details += [f"  flag: {f}" for f in result.flags]
        for idea in result.ideas:
            used = {kinds[x] for x in idea.based_on}
            size = idea.guide.sample_size
            rows.append({"kinds": len(used), "rf": bool(used & {"single_study", "future_work"}),
                         "close": idea.possibly_done,
                         "size": None if idea.design in REVIEWS else bool(size and size.per_group)})
            details.append(f"  - {idea.title} [{idea.design}] <- {', '.join(idea.based_on)}"
                           + (" · CLOSE WORK: " + idea.similar[0].title[:70] if idea.possibly_done else ""))
    sized = [r["size"] for r in rows if r["size"] is not None]
    metrics = {"ideas": len(rows), "dropped": dropped, "drop_rate": round(dropped / proposed, 3) if proposed else 0.0,
               "kinds_per_idea": _mean([r["kinds"] for r in rows]),
               "multi_kind": _mean([float(r["kinds"] >= 2) for r in rows]),
               "uses_single_or_future": _mean([float(r["rf"]) for r in rows]),
               "close_work": _mean([float(r["close"]) for r in rows]),
               "sample_size": _mean([float(x) for x in sized])}
    return metrics, details


# ---------- time travel ----------

def cutoff_year(report: ResearchReport) -> int | None:
    years = sorted(p.paper.year for p in report.papers if p.paper.year)
    return int(statistics.median_low(years)) if len(years) >= 4 else None


def cut_report(report: ResearchReport, cutoff: int) -> ResearchReport:
    """The topic as it looked in `cutoff`: only papers published by then, everything recounted by code."""
    papers = [p for p in report.papers if p.paper.year and p.paper.year <= cutoff]
    ids = {p.paper_id for p in papers}
    connections = []
    for c in report.connections:
        members = [m for m in c.members if m.paper in ids]
        if len({m.paper for m in members}) >= 2:
            connections.append(Connection(question=c.question, relation=relation_of([m.stance for m in members]),
                                          finding="", why_differ=None, members=members))
    facts = [paper_facts(p.in_text, p.study_type, p.analysis,
                         p.summary.summary.limitations if p.summary and p.summary.summary else [])
             for p in papers if p.analysis is not None]
    gaps = EvidenceGaps(n_papers=len(facts), gaps=find_gaps(profile(facts), report.field_family),
                        shared_limitations=shared_limitations(facts, report.field_family)) if facts else None
    return report.model_copy(update={"papers": papers, "connections": connections, "gaps": gaps, "ideas": None})


async def baseline_ideas(services: Services, report: ResearchReport) -> IdeaDrafts:
    s = services.ideas
    prompt = BASELINE.format(brief=report.plan.research_brief, field=report.field_family.replace("_", " "),
                             max_ideas=s.max_ideas)
    drafts, _ = await s.gateway.complete_structured([{"role": "user", "content": prompt}], IdeaDrafts,
                                                    purpose="ideas", max_tokens=s.max_tokens)
    return drafts


class LaterVerdict(BaseModel):
    study: int = Field(description="the number of the proposed study")
    done_by: int | None = Field(description="number of the later paper that carried out essentially this study, "
                                            "or null if none did")
    reason: str = Field(description="one short sentence")


class LaterVerdicts(BaseModel):
    verdicts: list[LaterVerdict]


JUDGE = """Below are proposed research studies. Under each are up to 3 papers published LATER.
For each proposed study decide: did one of its later papers carry out essentially this study? That means the same
main question, a similar population and the same kind of comparison or analysis. A paper on a related but
different question does not count. A review or meta-analysis counts only if the proposed study is itself a review.

{studies}

Give one verdict per proposed study."""

CANDIDATES = 3


async def later_candidates(services: Services, idea, year_from: int, topic_ids: set[str]) -> list:
    """The CANDIDATES later papers the cross-encoder ranks closest to the idea (never the topic's own papers)."""
    s = services.ideas
    try:
        works = [w for w in await s.search.search(idea.search_query, s.novelty_results, year_from=year_from)
                 if w.title and not ({w.doi, w.openalex_id} & topic_ids)]
    except Exception:
        return []
    if not works:
        return []
    scores = await s.reranker.scores(idea.question, [f"{w.title}. {(w.abstract or '')[:1200]}" for w in works])
    return [w for _, w in sorted(zip(scores, works), key=lambda x: -x[0])[:CANDIDATES]]


async def judge_later(services: Services, items: list[tuple]) -> dict[int, tuple[str, str]]:
    """items: (arm, idea, later papers). Returns {item index: (later paper, the judge's reason)} for every hit."""
    order = list(range(len(items)))
    random.Random(0).shuffle(order)                     # mix the arms: the judge can't tell which is which
    blocks = []
    for n, i in enumerate(order, 1):
        _, idea, works = items[i]
        papers = "\n".join(f"    [{k}] {w.title} ({w.year}): {(w.abstract or 'no abstract')[:600]}"
                           for k, w in enumerate(works, 1)) or "    (no later papers found)"
        blocks.append(f"Study {n}: {idea.question} (population: {idea.population}; design: {idea.design})\n{papers}")
    gateway = services.judge or services.ideas.gateway
    verdicts, _ = await gateway.complete_structured(
        [{"role": "user", "content": JUDGE.format(studies="\n\n".join(blocks))}], LaterVerdicts,
        purpose="judge", max_tokens=3000)
    out = {}
    for v in verdicts.verdicts:
        if 1 <= v.study <= len(order) and v.done_by is not None:
            i = order[v.study - 1]
            works = items[i][2]
            if 1 <= v.done_by <= len(works):
                w = works[v.done_by - 1]
                out[i] = (f"{w.title[:90]} ({w.year})", v.reason)
    return out


@suite("ideas-retro")
async def ideas_retro(cases: list[EvalCase], services: Services) -> SuiteResult:
    s = services.ideas
    details: list[str] = []
    grounded_n = grounded_hits = baseline_n = baseline_hits = 0
    for case in cases:
        report = await _load(services, case)
        cutoff = cutoff_year(report)
        if cutoff is None:
            details.append(f"{case.name}: skipped (fewer than 4 papers with a year)")
            continue
        past = cut_report(report, cutoff)
        if len(past.papers) < 3:
            details.append(f"{case.name}: skipped (only {len(past.papers)} papers up to {cutoff})")
            continue
        evidence = build_evidence(past, await s.future_work([p.paper_id for p in past.papers]))
        grounded, _ = await s.ideas_from(past, evidence, year_from=cutoff + 1)
        base = (await baseline_ideas(services, past)).ideas[:s.max_ideas]
        topic_ids = {x for p in report.papers for x in (p.paper.doi, p.paper.openalex_id) if x}
        items = [(arm, idea, await later_candidates(services, idea, cutoff + 1, topic_ids))
                 for arm, arm_ideas in (("grounded", grounded.ideas), ("baseline", base)) for idea in arm_ideas]
        found = await judge_later(services, items)
        g_hits = sum(i in found for i, item in enumerate(items) if item[0] == "grounded")
        b_hits = sum(i in found for i, item in enumerate(items) if item[0] == "baseline")
        grounded_n, grounded_hits = grounded_n + len(grounded.ideas), grounded_hits + g_hits
        baseline_n, baseline_hits = baseline_n + len(base), baseline_hits + b_hits
        details.append(f"{case.name}: cutoff {cutoff} ({len(past.papers)} of {len(report.papers)} papers, "
                       f"{len(evidence)} evidence items) · grounded {g_hits}/{len(grounded.ideas)} done later · "
                       f"baseline {b_hits}/{len(base)} done later")
        for i, (arm, idea, works) in enumerate(items):
            if i in found:
                details.append(f"  {arm} HIT: {idea.title} -> {found[i][0]} · judge: {found[i][1]}")
            else:
                details.append(f"  {arm} miss: {idea.title} ({len(works)} later candidates)")
    metrics = {"grounded_ideas": grounded_n,
               "grounded_hit_rate": round(grounded_hits / grounded_n, 3) if grounded_n else 0.0,
               "baseline_ideas": baseline_n,
               "baseline_hit_rate": round(baseline_hits / baseline_n, 3) if baseline_n else 0.0}
    return metrics, details
