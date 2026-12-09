"""
Ideas backtest (8 Dec 2026): would the Ideas step, knowing only the papers up to a cutoff year, have proposed
studies that researchers published later? How it works: app/services/idea_backtest.py.

    python -m app.evals run ideas-backtest [--cases growth_mindset] [--cutoff 2017] [--horizon 5]
                                           [--max-ideas 5] [--no-judge] [--budget 10]

Cases: evals/gold/ideas_backtest.yaml (a question, OpenAlex queries, a cutoff year; no researched topic needed).
LLM calls: 1 per case for the ideas + 1 per case for the judge (0 with --no-judge); --budget caps the total.

Metrics, per arm (grounded = the Ideas prompt on time-frozen evidence, baseline = a trivial code method):
    hit_rate          ideas with >= 1 verified later paper (judge said carries_out AND its quote is in the abstract)
    precision_at_k    verified matches among the k=3 later papers shown per idea
    years_to_first    median years from the cutoff to the first verified match (hits only)
    leak_flagged      ideas naming a post-cutoff year or a later paper's author (guard b)
    hit_rate_clean    hit rate without the flagged ideas
    lift              grounded hit_rate - baseline hit_rate: the number that says whether Ideas beat the baseline
Without the judge a "match" is a cross-encoder score >= IDEAS_POSSIBLY_DONE: a hint, not a verdict.
"""

from datetime import datetime, timezone

from app.evals.cases import EvalCase, split_cases
from app.evals.labels import GOLD_DIR, read_yaml
from app.evals.runner import Services, SuiteResult, suite
from app.services.idea_backtest import (ARMS, CANDIDATES, BacktestCase, BacktestOptions, CallBudget, CaseResult,
                                        arm_metrics)

BACKTEST_GOLD = GOLD_DIR / "ideas_backtest.yaml"
TRAINING_NOTE = ("Leakage: the ideas model ({model}) learned from text that very likely ends AFTER these cutoffs "
                 "({cutoffs}), so it may know the 'future' papers. Code removes later papers that are a past paper "
                 "or cited by one, and flags ideas that name a later year or author, but it cannot remove what the "
                 "model remembers: read every hit as an upper bound. The ungrounded arm (same model, no evidence) has the "
                 "same leakage, so grounded vs ungrounded shows what the evidence adds; the baseline (code) knows "
                 "nothing after the cutoff.")


def load_specs(path=BACKTEST_GOLD) -> dict[str, BacktestCase]:
    data = (read_yaml(path) if path.exists() else None) or {}
    return {name: BacktestCase(name=name, **entry) for name, entry in (data.get("cases") or {}).items()}


def backtest_cases(names: list[str] | None = None, split: str = "dev", path=BACKTEST_GOLD) -> list[EvalCase]:
    """The suite's cases as EvalCases (the runner lists their names); the specs are looked up by name."""
    specs = load_specs(path)
    unknown = [n for n in names or [] if n not in specs]
    if unknown:
        raise ValueError(f"no backtest case {', '.join(unknown)} (known: {', '.join(sorted(specs))})")
    now = datetime.now(timezone.utc)
    cases = [EvalCase(name=s.name, topic_id=0, topic=s.question, brief=s.question, field_family=s.field_family,
                      frozen_at=now, papers=[], holdout=s.split == "holdout", field=s.field)
             for s in specs.values() if not names or s.name in names]
    if not cases:
        raise ValueError(f"no backtest cases: add some to {path}")
    return split_cases(cases, split) if not names else cases


def case_lines(r: CaseResult) -> list[str]:
    if r.skipped:
        return [f"{r.case}: skipped ({r.skipped})"] + [f"  note: {n}" for n in r.notes]
    kinds = sorted({e.kind for e in r.evidence})
    out = [f"{r.case}: cutoff {r.cutoff}, later papers {r.cutoff + 1}-{r.cutoff + r.horizon} · {r.papers} past "
           f"papers · {len(r.evidence)} evidence items ({', '.join(kinds)}) · "
           f"{'judge' if r.judged else 'local cross-encoder line'}"]
    out += [f"  note: {n}" for n in r.notes]
    for x in r.ideas:
        head = f"  {x.arm} {'HIT' if x.hit else 'miss'}: {x.idea.title[:80]} · query \"{x.idea.search_query}\""
        if x.search_failed:
            head += " · later-paper search FAILED"
        if x.excluded:
            head += f" · {x.excluded} leak(s) removed"
        out.append(head)
        out += [f"    LEAK FLAG: {f}" for f in x.leak_flags]
        for c in x.candidates:
            verdict = c.verdict or "-"
            if c.verdict == "carries_out" and c.rejected:
                verdict += f" (NOT COUNTED: {c.rejected})"
            line = f"    [{c.score:.1f}] {verdict}: {c.work.title[:80]} ({c.work.year})"
            if c.verdict == "carries_out":
                line += f" · quote: \"{c.quote[:120]}\""
            out.append(line)
    return out


@suite("ideas-backtest")
async def ideas_backtest(cases: list[EvalCase], services: Services) -> SuiteResult:
    tester = services.backtester
    if tester is None:
        raise ValueError("the ideas-backtest suite needs the IdeaBacktester (run it through `python -m app.evals run`)")
    options = services.backtest or BacktestOptions()
    budget = CallBudget(options.budget)
    specs = load_specs()
    results: list[CaseResult] = []
    for case in cases:
        spec = specs.get(case.name)
        if spec is None:
            raise ValueError(f"no backtest case '{case.name}' in {BACKTEST_GOLD.name}")
        results.append(await tester.run_case(spec, options, budget, judge=services.judge if options.judge else None))

    ideas = [x for r in results for x in r.ideas]
    metrics: dict[str, float] = {}
    for arm in ARMS:
        metrics |= {f"{arm}_{k}": v for k, v in arm_metrics([x for x in ideas if x.arm == arm]).items()}
    metrics["lift"] = round(metrics["grounded_hit_rate"] - metrics["baseline_hit_rate"], 3)
    metrics["lift_vs_ungrounded"] = round(metrics["grounded_hit_rate"] - metrics["ungrounded_hit_rate"], 3)
    metrics["k"] = CANDIDATES
    metrics["leaks_removed"] = sum(x.excluded for x in ideas)
    said = [c for x in ideas for c in x.candidates if c.verdict == "carries_out"]
    metrics["judge_carries_out"] = len(said)
    metrics["rejected_judge_dims"] = sum(c.rejected.startswith("judge:") for c in said)
    metrics["rejected_quote"] = sum(c.rejected.startswith("quote") for c in said)
    metrics["rejected_design"] = sum(c.rejected.startswith("abstract") for c in said)
    metrics["cases_run"] = sum(r.skipped is None for r in results)
    metrics["cases_judged"] = sum(r.judged for r in results)
    metrics["llm_calls"] = budget.used

    routed = tester.ideas.gateway.providers_for("ideas")[0]
    cutoffs = ", ".join(sorted({str(r.cutoff) for r in results}))
    details = [TRAINING_NOTE.format(model=f"{routed.name} {routed.model}", cutoffs=cutoffs),
               f"Options: max_ideas {options.max_ideas} · judge {'on (strict)' if options.judge else 'off'} · ungrounded "
               f"arm {'on' if options.ungrounded else 'off'} · budget "
               f"{options.budget} LLM calls ({budget.used} used) · {options.papers} past papers per case"]
    for r in results:
        details += case_lines(r)
    return metrics, details
