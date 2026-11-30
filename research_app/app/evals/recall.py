"""
Search recall with "borrowed gold" (step 6.5, part B): does our search find the studies experts found?

    prefill   evals/gold/recall_<case>.yaml: the reference lists of the case's systematic reviews and
              meta-analyses (from OpenAlex), merged; a reference is pre-marked `include: true` when 2+ of
              the reviews cite it or its title shares most of the topic's words. YOU confirm the list.
    suite     runs the LIVE search again (plan + search + prefilter + adaptive screening + shortlist, nothing
              saved) and follows every gold paper through the stages: found -> kept by the prefilter -> sent to
              screening -> marked relevant -> shortlisted -> selected. Every loss gets its stage AND its reason
              (the per-stage loss table, 30 Nov 2026), so you can see WHERE and WHY papers get lost.
              It also counts what each source contributed (which sources are worth their time?).

Gold per case: the reviewed recall_<case>.yaml; a case without one (triceps has no systematic review to
borrow from) uses YOUR "relevant" screening labels (gold/screening.yaml) instead. Those papers were found by
an earlier run of this search, so their "found" recall is optimistic; the later stages are a fair test.

Limits: a review's references are not exactly its included studies (your check fixes that), and
they only cover what was published before the review.
"""

import re
from collections import Counter
from dataclasses import dataclass

from app.config import get_settings
from app.domain.schemas import Candidate, PaperRecord, PaperScreening
from app.evals.cases import EvalCase
from app.evals.labels import load_recall_gold, load_screening_gold, recall_path, write_yaml
from app.evals.runner import Services, SuiteResult, suite
from app.integrations.sources.openalex import OpenAlexClient
from app.services.prefilter import keywords, prefilter
from app.services.research_service import screen_adaptive
from app.services.selection import MIN_RELEVANCE, ScoredPaper, score_paper, select_best
from app.services.trust import assess_trust, field_family

REVIEW_TYPES = {"meta_analysis", "systematic_review"}
MIN_REVIEWS = 2                 # cited by this many reviews -> pre-marked as a key study
TITLE_SHARE = 0.6               # or: the title contains this share of the topic's words


def norm_title(title: str | None) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))


def same_paper(gold: dict, paper: PaperRecord) -> bool:
    """DOI, then OpenAlex id, then the normalised title."""
    if gold.get("doi") and paper.doi and gold["doi"].lower() == paper.doi.lower():
        return True
    if gold.get("openalex_id") and gold["openalex_id"] == paper.openalex_id:
        return True
    return bool(gold.get("title")) and norm_title(gold["title"]) == norm_title(paper.title)


def premark(title: str, topic_words: set[str], cited_by: int) -> bool:
    if cited_by >= MIN_REVIEWS:
        return True
    words = keywords([title])
    needed = max(2, round(len(topic_words) * TITLE_SHARE))
    return len(words & topic_words) >= min(needed, len(topic_words))


async def prefill_recall(case: EvalCase, openalex: OpenAlexClient, force: bool = False) -> tuple[str, int, int]:
    """Write recall_<case>.yaml. Returns (path, references, pre-marked)."""
    path = recall_path(case.name)
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists and may hold your labels (use --force to replace it)")
    reviews = [p for p in case.papers if p.study_type in REVIEW_TYPES and p.paper.openalex_id]
    if not reviews:
        raise ValueError(f"case '{case.name}' has no systematic review or meta-analysis with an OpenAlex id")
    merged: dict[str, dict] = {}
    for review in reviews:
        for ref in await openalex.references(review.paper.openalex_id):
            entry = merged.setdefault(ref.openalex_id, {
                "openalex_id": ref.openalex_id, "doi": ref.doi, "title": ref.title, "year": ref.year,
                "type": ref.publication_type, "cited_by_reviews": []})
            entry["cited_by_reviews"].append(review.label)
    topic_words = keywords([case.topic])
    papers = []
    for e in sorted(merged.values(), key=lambda e: (-len(e["cited_by_reviews"]), e["title"].lower())):
        e["include"] = premark(e["title"], topic_words, len(e["cited_by_reviews"]))
        papers.append(e)
    how_to = ("Gold = the studies a good search for this topic should find. `include: true` was pre-marked "
              f"(cited by {MIN_REVIEWS}+ reviews, or the title matches the topic). Set include: false for "
              "background papers (methods, physiology, other populations) and true for any study that "
              "belongs. Then set `reviewed: true`.")
    write_yaml(path, {"how_to": how_to, "case": case.name, "topic": case.topic,
                      "reviews": [r.label for r in reviews], "reviewed": False, "papers": papers})
    return str(path), len(papers), sum(p["include"] for p in papers)


def share(part: int, whole: int) -> float:
    return part / whole if whole else 0.0


STAGES = ("found", "prefiltered", "screened", "relevant", "shortlisted", "selected")
LOST_AT = {"found": "SEARCH", "prefiltered": "PREFILTER", "screened": "NOT SCREENED", "relevant": "SCREENING",
           "shortlisted": "SHORTLIST", "selected": "SELECTION"}   # stage not reached -> where it was lost


def gold_for(case: EvalCase) -> tuple[list[dict], str] | None:
    """(gold papers, kind): the reviewed recall file, else your 'relevant' screening labels, else None."""
    gold = load_recall_gold(case.name)
    if gold is not None:
        return gold, "reviews"
    try:
        labels = load_screening_gold().get(case.name, {})
    except (FileNotFoundError, ValueError):
        return None
    papers = [{"title": c.paper.title, "doi": c.paper.doi, "openalex_id": c.paper.openalex_id, "year": c.paper.year}
              for c in case.candidates if labels.get(c.key, {}).get("gold") == "relevant"]
    return (papers, "screening labels") if papers else None


@dataclass
class GoldTrace:
    gold: dict
    reached: str                     # the last stage this gold paper reached ("" = not even found)
    reason: str = ""                 # why it went no further

    @property
    def lost_at(self) -> str | None:
        """The stage it was lost at (None: selected)."""
        if self.reached == STAGES[-1]:
            return None
        return LOST_AT[STAGES[STAGES.index(self.reached) + 1] if self.reached else STAGES[0]]


def closest_query(title: str, queries: list[str]) -> str:
    """'closest query "x" has 2 of its 4 words in the title': why a search may have missed a paper."""
    words = keywords([title])

    def match(q: str) -> tuple[float, int]:
        q_words = keywords([q])
        return len(q_words & words) / max(1, len(q_words)), -len(q)

    best = max(queries, key=match, default="")
    q_words = keywords([best])
    return f'closest query "{best}" has {len(q_words & words)} of its {len(q_words)} words in the title'


def trace_gold(gold: list[dict], candidates: list[Candidate], queries: list[str], kept: list[Candidate],
               screened: int, screenings: dict[int, PaperScreening], shortlist: list[ScoredPaper], select_max: int,
               field: str, per_query: int) -> list[GoldTrace]:
    """Follow every gold paper through the stages; for each loss, the stage AND the reason (pure code)."""
    ranked = prefilter(candidates, queries, keep=len(candidates))           # every candidate's prefilter rank
    rank_of = {id(c): i + 1 for i, c in enumerate(ranked)}
    kept_at = {id(c): i for i, c in enumerate(kept)}
    place = {sp.index: k + 1 for k, sp in enumerate(shortlist)}
    cutoff = min((sp.score for sp in shortlist), default=0.0)
    traces = []
    for g in gold:
        hit = next((c for c in candidates if same_paper(g, c.paper)), None)
        if hit is None:
            traces.append(GoldTrace(g, "", f"not in any query's top {per_query}; "
                                           + closest_query(g.get("title") or "", queries)))
            continue
        sources = ", ".join(sorted({f.source for f in hit.found_by}))
        index = kept_at.get(id(hit))
        if index is None:
            traces.append(GoldTrace(g, "found", f"prefilter rank {rank_of[id(hit)]} of {len(candidates)}, keeps "
                                                f"{len(kept)} (found by {len(hit.found_by)} queries, {sources})"))
            continue
        if index >= screened:
            traces.append(GoldTrace(g, "prefiltered", f"prefilter rank {index + 1}; screening stopped after "
                                                      f"{screened} papers"))
            continue
        verdict = screenings.get(index)
        if verdict is None:
            traces.append(GoldTrace(g, "screened", "no verdict (screening batch failed)"))
            continue
        if verdict.relevance < MIN_RELEVANCE:
            traces.append(GoldTrace(g, "screened", f"{verdict.relevance}/10: {verdict.reason}"))
            continue
        if index not in place:
            trust = assess_trust(hit.paper, verdict.study_type, field)
            score, _ = score_paper(hit.paper, verdict, trust)
            traces.append(GoldTrace(g, "relevant", f"{verdict.relevance}/10, {verdict.study_type}, trust "
                                                   f"{trust.level}/5: score {score:.3f} vs the shortlist's lowest "
                                                   f"{cutoff:.3f} (or too similar to a picked paper)"))
            continue
        if place[index] > select_max:
            traces.append(GoldTrace(g, "shortlisted", f"shortlist place {place[index]}, the selection keeps "
                                                      f"{select_max} (before the full-text preference)"))
            continue
        traces.append(GoldTrace(g, "selected"))
    return traces


def stage_counts(traces: list[GoldTrace]) -> dict[str, int]:
    """How many gold papers reached each stage (one that reached 'relevant' was also found, kept and screened)."""
    return {stage: sum(bool(t.reached) and STAGES.index(t.reached) >= k for t in traces)
            for k, stage in enumerate(STAGES)}


def loss_table(case: str, kind: str, traces: list[GoldTrace]) -> list[str]:
    """The per-stage loss table as scorecard lines: the funnel, the losses per stage, then every lost gold
    paper with its reason (search losses first)."""
    n = stage_counts(traces)
    lines = [f"LOSS TABLE · {case} ({len(traces)} gold, {kind}): " + " → ".join(f"{s} {n[s]}" for s in STAGES)]
    lost = Counter(t.lost_at for t in traces if t.lost_at)
    lines.append(f"LOSSES · {case}: " + ", ".join(f"{LOST_AT[s]} {lost.get(LOST_AT[s], 0)}" for s in STAGES))
    for t in sorted((t for t in traces if t.lost_at), key=lambda t: STAGES.index(t.reached) if t.reached else -1):
        lines.append(f"LOST AT {t.lost_at} · {case} · {t.gold.get('year')} {(t.gold.get('title') or '')[:85]} "
                     f"· {t.reason}")
    return lines


def labelled_screening(case: EvalCase, papers: list[PaperRecord], screenings: dict[int, PaperScreening]) -> Counter:
    """Screened papers that carry YOUR screening label: true/false positives and misses of 'relevant'."""
    try:
        labels = load_screening_gold().get(case.name, {})
    except (FileNotFoundError, ValueError):
        return Counter()
    gold = [({"title": c.paper.title, "doi": c.paper.doi, "openalex_id": c.paper.openalex_id}, labels[c.key]["gold"])
            for c in case.candidates if c.key in labels]
    out: Counter = Counter()
    for i, verdict in screenings.items():
        label = next((bucket for g, bucket in gold if same_paper(g, papers[i])), None)
        if label is None:
            continue
        ai, truth = verdict.relevance >= MIN_RELEVANCE, label == "relevant"
        out.update(labelled=1, tp=int(ai and truth), fp=int(ai and not truth), fn=int(truth and not ai))
    return out


@suite("search-recall")
async def search_recall(cases: list[EvalCase], services: Services) -> SuiteResult:
    """Live search for each case with gold; recall at every stage (with the reason for every loss) + per source."""
    if services.discovery is None or services.screener is None:
        raise ValueError("the search-recall suite needs the discovery and screening services")
    s = get_settings()
    totals, details, per_case = Counter(), [], {}
    found_by_source, unique_by_source, results_by_source = Counter(), Counter(), Counter()
    used = 0
    gate_before = dict(getattr(services.screener, "gate_counts", {}))
    agent = type(getattr(services.discovery, "agent", None)).__name__ if getattr(services.discovery, "agent", None) else "off"
    details.append(f"search agent: {agent} ({getattr(services.discovery, 'agent_rounds', 0)} extra rounds at most) · "
                   f"prefilter keeps {s.prefilter_keep} · screening {s.screen_first} then {s.screen_step} at a time, "
                   f"stops at {s.screen_enough_factor}x the shortlist relevant or a round under {s.screen_min_yield:.0%}")
    shortlist_size = max(s.fulltext_shortlist, s.select_max) if s.fulltext_enabled else s.select_max  # as research does
    for case in cases:
        found_gold = gold_for(case)
        if found_gold is None:
            continue
        gold, kind = found_gold
        used += 1
        # the stored plan keeps the queries fixed between runs; --replan tests the planner itself
        outcome = await services.discovery.search_only(case.topic, plan=None if services.replan else case.plan)
        if services.replan:
            details.append(f"{case.name} · queries: {outcome.plan.queries}")
        for r in outcome.agent_rounds:
            details.append(f"{case.name} · agent round {r['round']}: done={r['done']} "
                           f"new={r['new_queries']} (+{r.get('new_papers', 0)} papers) · gaps: {r['gaps']}")
        kept = prefilter(outcome.candidates, outcome.queries, keep=s.prefilter_keep)
        papers = [c.paper for c in kept]
        if services.abstracts is not None:         # as research does: missing abstracts from PubMed (nothing saved)
            filled = await services.abstracts.fill(papers)
            details.append(f"{case.name} · abstracts: {filled.summary()}")
            per_case.update({f"{case.name}_no_abstract": float(filled.missing),
                             f"{case.name}_abstract_pubmed": float(filled.fetched)})
            totals.update(no_abstract=filled.missing, abstract_pubmed=filled.fetched, pubmed_requests=filled.requests)
        screenings, screened = await screen_adaptive(
            services.screener, outcome.plan.research_brief, papers, first=s.screen_first, step=s.screen_step,
            enough=shortlist_size * s.screen_enough_factor, min_yield=s.screen_min_yield)
        field = field_family(outcome.plan)
        shortlist = select_best(papers, screenings, field, k_max=shortlist_size, k_min=s.select_min).picked
        traces = trace_gold(gold, outcome.candidates, outcome.queries, kept, screened, screenings, shortlist,
                            s.select_max, field, s.results_per_query)
        details += loss_table(case.name, kind, traces)
        counts = stage_counts(traces)
        relevant = sum(v.relevance >= MIN_RELEVANCE for v in screenings.values())
        per_case.update({f"{case.name}_recall_{stage}": share(counts[stage], len(gold)) for stage in STAGES})
        per_case.update({f"{case.name}_candidates": float(len(outcome.candidates)),
                         f"{case.name}_screened": float(screened), f"{case.name}_marked_relevant": float(relevant)})
        totals.update(gold=len(gold), candidates=len(outcome.candidates), source_errors=len(outcome.errors),
                      agent_queries=len(outcome.agent_queries), screened_papers=screened, relevant_papers=relevant)
        totals.update(counts)
        totals.update(labelled_screening(case, papers, screenings))
        results_by_source.update(r.source for r in outcome.records)
        details += [f"{case.name} · source error: {e}" for e in outcome.errors[:5]]
        for g in gold:
            hit = next((c for c in outcome.candidates if same_paper(g, c.paper)), None)
            if hit is not None:
                sources = {f.source for f in hit.found_by}
                found_by_source.update(sources)
                if len(sources) == 1:
                    unique_by_source.update(sources)
    if not used:
        raise ValueError("no case has gold: run `python -m app.evals prefill recall <case>` (or label its screening)")
    g = totals["gold"]
    metrics = {"gold_size": float(g), "candidates": float(totals["candidates"])}
    metrics.update({f"recall_{stage}": share(totals[stage], g) for stage in STAGES})
    metrics.update({"screened_papers": float(totals["screened_papers"]),
                    "marked_relevant_papers": float(totals["relevant_papers"]),
                    # screening quality on the screened papers that carry YOUR label (gold/screening.yaml)
                    "screen_labelled": float(totals["labelled"]),
                    "screen_precision_labelled": share(totals["tp"], totals["tp"] + totals["fp"]),
                    "screen_recall_labelled": share(totals["tp"], totals["tp"] + totals["fn"]),
                    "source_errors": float(totals["source_errors"]), "agent_queries": float(totals["agent_queries"])})
    if services.abstracts is not None:
        metrics.update({"kept_without_abstract": float(totals["no_abstract"]),
                        "abstracts_from_pubmed": float(totals["abstract_pubmed"]),
                        "pubmed_requests": float(totals["pubmed_requests"])})
    for key in ("gate_included", "gate_excluded", "sent_to_llm"):      # screening's embedding gate (30 Nov 2026)
        metrics[key] = float(getattr(services.screener, "gate_counts", {}).get(key, 0) - gate_before.get(key, 0))
    metrics.update(per_case)
    for source in sorted(set(results_by_source) | set(found_by_source)):
        metrics[f"results_{source}"] = float(results_by_source[source])         # raw results returned
        metrics[f"gold_found_by_{source}"] = float(found_by_source[source])     # gold papers it found
        metrics[f"gold_only_{source}"] = float(unique_by_source[source])        # ...that no other source found
    return metrics, details
