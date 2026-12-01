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

Review cases (30 Nov 2026, cases.build_review_case): one review each, gold filtered to primary studies by code
+ manual drops. Gold is INCOMPLETE, so RECALL is the main metric; a selected paper outside the gold is not
necessarily wrong (precision against gold is a lower bound). Leakage: every case's gold-source review(s) and,
for review cases, the works citing them are removed from the results, and citation chasing is told not to
start from them. Held-out cases are marked HOLDOUT in the details: never tune on them. A review case has no
stored plan at first: its first run pins the planner's plan into the case file, so later runs reuse the queries.
"""

import inspect
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass

from app.config import get_settings
from app.domain.schemas import Candidate, PaperRecord, PaperScreening
from app.evals.cases import EvalCase, leakage_for, save_case
from app.evals.labels import load_recall_gold, load_screening_gold, recall_path, write_yaml
from app.evals.runner import Services, SuiteResult, suite
from app.integrations.sources.openalex import OpenAlexClient
from app.services.prefilter import Ranking, keywords, prefilter, rank_for_screening, semantic_rank_options
from app.services.research_service import screen_adaptive, screened_similarities
from app.services.selection import (DUPLICATE_AT, MIN_RELEVANCE, REVIEW_TYPES as REVIEW_DESIGNS, ScoredPaper, score_paper,
                                    search_signals, select_best, similarity)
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
               field: str, per_query: int, passed_over: dict[int, str] | None = None,
               ranked: list[Candidate] | None = None) -> list[GoldTrace]:
    """Follow every gold paper through the stages; for each loss, the stage AND the reason (pure code).
    `ranked`: every candidate in the run's ranking order (default: the word prefilter's)."""
    ranked = ranked or prefilter(candidates, queries, keep=len(candidates))   # every candidate's prefilter rank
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
        if index not in place and passed_over and index in passed_over:     # the selection's own reason
            trust = assess_trust(hit.paper, verdict.study_type, field)
            traces.append(GoldTrace(g, "relevant", f"{verdict.relevance}/10, {verdict.study_type}, trust "
                                                   f"{trust.level}/5: {passed_over[index]}"))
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


PRIMARY_TRIALS = {"randomized_trial", "non_randomized_trial", "single_arm_trial"}


def selection_quality(gold: list[dict], papers: list[PaperRecord], screenings: dict[int, PaperScreening],
                      picked: list[ScoredPaper], k: int) -> dict[str, float]:
    """How good the final `k` papers are (1 Dec 2026), not recall (capped at k / gold):
    - selected_gold: gold papers among the k;
    - best_possible: an oracle picking from the SAME relevant pool (screened >= MIN_RELEVANCE): min(k, gold there);
    - selection_efficiency = selected_gold / min(k - reviews picked, gold in the relevant pool): how many of the
      primary-study places went to gold, given what was available (gold = primary studies; 1.0 when none was);
    - ndcg: gold by place (1/log2(place + 1)), against the oracle's ideal order;
    - composition: reviews, randomised trials, other primary studies, near-duplicates of an earlier pick
      (same normalised title or keyword overlap >= the selection's DUPLICATE_AT) and the median year."""
    top = picked[:k]
    is_gold = [any(same_paper(g, sp.paper) for g in gold) for sp in top]
    pool = sum(any(same_paper(g, papers[i]) for g in gold) for i, v in screenings.items()
               if v.relevance >= MIN_RELEVANCE)
    reviews = sum(sp.screening.study_type in REVIEW_DESIGNS for sp in top)
    rcts = sum(sp.screening.study_type in PRIMARY_TRIALS for sp in top)
    duplicates = sum(any(norm_title(sp.paper.title) == norm_title(p.paper.title)
                         or similarity(sp.paper, p.paper) >= DUPLICATE_AT for p in top[:n])
                     for n, sp in enumerate(top))
    room = min(k - reviews, pool)
    best = min(k, pool)
    dcg = sum(1 / math.log2(n + 2) for n, g in enumerate(is_gold) if g)
    ideal = sum(1 / math.log2(n + 2) for n in range(best))
    years = [sp.paper.year for sp in top if sp.paper.year]
    return {"selected_gold": float(sum(is_gold)), "gold_relevant_pool": float(pool), "best_possible": float(best),
            "efficiency_room": float(room), "selection_efficiency": sum(is_gold) / room if room else 1.0,
            "ndcg": dcg / ideal if ideal else 1.0, "reviews": float(reviews), "rcts": float(rcts),
            "other_primary": float(len(top) - reviews - rcts), "duplicates": float(duplicates),
            "median_year": float(statistics.median(years)) if years else 0.0}


def quality_line(case: str, q: dict[str, float]) -> str:
    return (f"SELECTION QUALITY · {case}: gold {q['selected_gold']:.0f} of the 10 (best possible "
            f"{q['best_possible']:.0f}; efficiency {q['selection_efficiency']:.2f} = gold / min(places left after "
            f"reviews, gold judged relevant {q['gold_relevant_pool']:.0f}); nDCG {q['ndcg']:.2f}) · "
            f"{q['reviews']:.0f} reviews, {q['rcts']:.0f} trials, {q['other_primary']:.0f} other primary, "
            f"{q['duplicates']:.0f} near-duplicates, median year {q['median_year']:.0f}")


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


def leakage_records(case: EvalCase) -> list[PaperRecord]:
    """The case's leakage list (its gold-source review + works citing it) as records the search can match."""
    return [PaperRecord(source="eval", title=x.get("title") or "", doi=x.get("doi"), openalex_id=x.get("openalex_id"))
            for x in leakage_for(case)]


async def rank_screening_order(screener, outcome, s) -> Ranking:
    """The research pipeline's ranking (ResearchService._rank): semantic when enabled and the screener embeds."""
    similar = getattr(screener, "similarities", None) if getattr(screener, "embedder", None) else None
    options = semantic_rank_options(s)
    if options is None or similar is None:
        return await rank_for_screening(outcome.candidates, outcome.queries, len(outcome.candidates))
    brief = outcome.plan.research_brief
    return await rank_for_screening(outcome.candidates, outcome.queries, len(outcome.candidates),
                                    lambda papers: similar(brief, papers), pool=options.pool,
                                    weight=options.weight, timeout_s=options.timeout_s)


async def search_without_leaks(discovery, topic: str, plan, leaks: list[PaperRecord]):
    """search_only, telling citation chasing not to start from the leaked papers (when it supports that)."""
    if leaks and "exclude_seeds" in inspect.signature(discovery.search_only).parameters:
        return await discovery.search_only(topic, plan=plan, exclude_seeds=leaks)
    return await discovery.search_only(topic, plan=plan)


def drop_leaks(outcome, leaks: list[PaperRecord]) -> int:
    """Remove the leaked papers from the results (whatever found them: a query, the agent, citation chasing).
    Updates `outcome`; returns how many candidates were removed."""
    if not leaks:
        return 0
    ids = {x.openalex_id for x in leaks if x.openalex_id}
    dois = {x.doi.lower() for x in leaks if x.doi}
    titles = {norm_title(x.title) for x in leaks if x.title}

    def leaked(p: PaperRecord) -> bool:
        return (p.openalex_id in ids) or bool(p.doi and p.doi.lower() in dois) or norm_title(p.title) in titles
    before = len(outcome.candidates)
    outcome.candidates = [c for c in outcome.candidates if not leaked(c.paper)]
    outcome.records = [r for r in outcome.records if not leaked(r)]
    return before - len(outcome.candidates)


def case_header(case: EvalCase, kind: str, gold: int, leaks: int, removed: int) -> str:
    """One line per case: split, field, gold, leakage. Gold is incomplete, so recall is the main number."""
    split = "HOLDOUT (test case: do not tune on it)" if case.holdout else "dev"
    return (f"CASE {case.name} · {split} · {case.field or case.field_family} · \"{case.topic}\" · {gold} gold "
            f"({kind}) · {leaks} leakage papers kept out, {removed} of them were found and removed")


@suite("search-recall")
async def search_recall(cases: list[EvalCase], services: Services) -> SuiteResult:
    """Live search for each case with gold; recall at every stage (with the reason for every loss) + per source."""
    if services.discovery is None or services.screener is None:
        raise ValueError("the search-recall suite needs the discovery and screening services")
    s = get_settings()
    totals, details, per_case = Counter(), [], {}
    found_by_source, unique_by_source, results_by_source = Counter(), Counter(), Counter()
    used = 0
    ndcgs: list[float] = []
    by_split: dict[str, Counter] = {}          # dev vs HOLDOUT recall, reported apart when a run has both
    gate_before = dict(getattr(services.screener, "gate_counts", {}))
    agent = type(getattr(services.discovery, "agent", None)).__name__ if getattr(services.discovery, "agent", None) else "off"
    details.append(f"search agent: {agent} ({getattr(services.discovery, 'agent_rounds', 0)} extra rounds at most) · "
                   f"prefilter keeps {s.prefilter_keep} · screening {s.screen_first} then {s.screen_step} at a time, "
                   f"stops at {s.screen_enough_factor}x the shortlist relevant or a round under {s.screen_min_yield:.0%} · "
                   + (f"ranking words + {s.semantic_rank_weight} x brief similarity (best {s.semantic_rank_pool} by words "
                      "embedded)" if semantic_rank_options(s) else "ranking by words only"))
    details.append("gold is incomplete: recall is the main metric; precision against gold is only a lower bound")
    shortlist_size = max(s.fulltext_shortlist, s.select_max) if s.fulltext_enabled else s.select_max  # as research does
    for case in cases:
        found_gold = gold_for(case)
        if found_gold is None:
            continue
        gold, kind = found_gold
        used += 1
        # the stored plan keeps the queries fixed between runs; --replan tests the planner itself
        leaks = leakage_records(case)
        outcome = await search_without_leaks(services.discovery, case.topic,
                                             None if services.replan else case.plan, leaks)
        removed = drop_leaks(outcome, leaks)
        details.append(case_header(case, kind, len(gold), len(leaks), removed))
        if case.recall_only and case.plan is None and not services.replan:   # first run pins the plan (same queries)
            case.plan = outcome.plan
            save_case(case)
            details.append(f"{case.name} · plan pinned to the case file: {outcome.plan.queries}")
        if services.replan:
            details.append(f"{case.name} · queries: {outcome.plan.queries}")
        for r in outcome.agent_rounds:
            details.append(f"{case.name} · agent round {r['round']}: done={r['done']} "
                           f"new={r['new_queries']} (+{r.get('new_papers', 0)} papers) · gaps: {r['gaps']}")
        ranking = await rank_screening_order(services.screener, outcome, s)     # as research does
        kept = ranking.kept[:s.prefilter_keep]
        details.append(f"{case.name} · ranking: {'words + brief similarity' if ranking.semantic else 'words'}"
                       f" ({ranking.embedded} embedded){' · ' + ranking.error if ranking.error else ''}")
        totals.update(embedded=ranking.embedded)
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
        sims = await screened_similarities(services.screener, outcome.plan.research_brief, papers, screenings)
        chosen = select_best(papers, screenings, field, k_max=shortlist_size, k_min=s.select_min,      # as research does
                             signals=search_signals(kept, list(screenings), sims), k_final=s.select_max)
        shortlist = chosen.picked
        traces = trace_gold(gold, outcome.candidates, outcome.queries, kept, screened, screenings, shortlist,
                            s.select_max, field, s.results_per_query, chosen.passed_over, ranked=ranking.kept)
        details += loss_table(case.name, kind, traces)
        counts = stage_counts(traces)
        relevant = sum(v.relevance >= MIN_RELEVANCE for v in screenings.values())
        per_case.update({f"{case.name}_recall_{stage}": share(counts[stage], len(gold)) for stage in STAGES})
        per_case.update({f"{case.name}_candidates": float(len(outcome.candidates)),
                         f"{case.name}_screened": float(screened), f"{case.name}_marked_relevant": float(relevant)})
        # what the selection is made of: reviews vs primary studies among the final places (before full text)
        quality = selection_quality(gold, papers, screenings, shortlist, s.select_max)
        details.append(quality_line(case.name, quality))
        per_case[f"{case.name}_selected_reviews"] = quality["reviews"]
        per_case.update({f"{case.name}_{key}": quality[key] for key in
                         ("selected_gold", "best_possible", "selection_efficiency", "ndcg", "rcts", "other_primary",
                          "duplicates", "median_year")})
        totals.update(q_gold=quality["selected_gold"], q_best=quality["best_possible"],
                      q_room=quality["efficiency_room"], q_reviews=quality["reviews"], q_dup=quality["duplicates"],
                      q_rcts=quality["rcts"])
        ndcgs.append(quality["ndcg"])
        totals.update(gold=len(gold), candidates=len(outcome.candidates), source_errors=len(outcome.errors),
                      agent_queries=len(outcome.agent_queries), screened_papers=screened, relevant_papers=relevant)
        totals.update(counts)
        by_split.setdefault("holdout" if case.holdout else "dev", Counter()).update(gold=len(gold), **counts)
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
                    "source_errors": float(totals["source_errors"]), "agent_queries": float(totals["agent_queries"]),
                    "embedded_for_ranking": float(totals["embedded"]),
                    # quality of the final 10 (1 Dec 2026): see selection_quality
                    "selected_gold": float(totals["q_gold"]), "selected_best_possible": float(totals["q_best"]),
                    "selection_efficiency": share(totals["q_gold"], totals["q_room"]),
                    "selection_ndcg_mean": sum(ndcgs) / len(ndcgs) if ndcgs else 0.0,
                    "selected_reviews_total": float(totals["q_reviews"]),
                    "selected_trials_total": float(totals["q_rcts"]),
                    "selected_duplicates_total": float(totals["q_dup"])})
    if services.abstracts is not None:
        metrics.update({"kept_without_abstract": float(totals["no_abstract"]),
                        "abstracts_from_pubmed": float(totals["abstract_pubmed"]),
                        "pubmed_requests": float(totals["pubmed_requests"])})
    for key in ("gate_included", "gate_excluded", "sent_to_llm", "borderline_raised"):      # screening's embedding gate (30 Nov 2026)
        metrics[key] = float(getattr(services.screener, "gate_counts", {}).get(key, 0) - gate_before.get(key, 0))
    if len(by_split) > 1:
        for split, n in sorted(by_split.items()):
            metrics.update({f"{split}_recall_{stage}": share(n[stage], n["gold"]) for stage in STAGES})
    metrics.update(per_case)
    for source in sorted(set(results_by_source) | set(found_by_source)):
        metrics[f"results_{source}"] = float(results_by_source[source])         # raw results returned
        metrics[f"gold_found_by_{source}"] = float(found_by_source[source])     # gold papers it found
        metrics[f"gold_only_{source}"] = float(unique_by_source[source])        # ...that no other source found
    return metrics, details
