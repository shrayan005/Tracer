"""
Synthesis-one-call suite (8 Dec 2026, SYNTHESIS_ONE_CALL): are connections and the gap write-up as good from ONE
call as from the two separate calls?

Uses the reviewed cases of evals/gold/connections.yaml (frozen claims + your gold groups). Each run asks both ways,
one after the other, on the same input:

    separate   ConnectionService.connect + GapService.find (2 calls, connect on groq, gaps on gemini)
    combined   CombinedSynthesis.run (1 call, on groq)

    pair_precision_* / pair_recall_*   claim pairs linked, against your gold groups (as in the connections suite)
    groups_found_*                     gold groups matched by an AI group (Jaccard >= 0.5)
    stance_accuracy_*                  stances of the claims both groups share
    write_up_kept_*                    share of runs whose gap write-up passed the number checks
    studies_*                          suggested next studies kept, per run
    calls_*                            LLM requests (a retry on another provider counts as one)

The gap facts come from the frozen papers (n, sex, duration; quality items "not reported"), so the counted gaps are
the same both ways. Run it more than once: one connect call varies a lot between runs (see the connections suite).
"""

from app.domain.schemas import Connection
from app.evals.cases import EvalCase
from app.evals.connections_eval import MATCH, as_input, claim_ids, jaccard, load_connections_gold, pairs
from app.evals.runner import Services, SuiteResult, suite
from app.services.connection_service import ConnectionService
from app.services.gap_service import GapService, PaperFacts
from app.services.synthesis_call import CombinedSynthesis

WAYS = ("separate", "combined")
FACT_NAMES = ("control_group", "randomized", "blinded", "statistics_reported", "effect_sizes",
              "conflicts_declared", "data_available")


class CountingGateway:
    """The gateway, counting structured calls; everything else (routes, providers) is the real gateway's."""

    def __init__(self, gateway):
        self.gateway, self.calls = gateway, 0

    def __getattr__(self, name):
        return getattr(self.gateway, name)

    async def complete_structured(self, *args, **kwargs):
        self.calls += 1
        return await self.gateway.complete_structured(*args, **kwargs)


def facts_of(paper: dict) -> PaperFacts:
    """A frozen paper -> what the gap step counts."""
    return PaperFacts(label=paper["label"], study_type=paper["study_type"], based_on="abstract",
                      sample_size=paper.get("n"), sex=paper["sex"], duration=paper["duration"],
                      facts={f: "not reported" for f in FACT_NAMES})


def score(gold_groups: list[dict[str, str]], found: list[Connection], keys: list[int]) -> dict[str, float]:
    """One run's connections against the gold groups (the connections suite's measures)."""
    ai_groups = [claim_ids(c, keys) for c in found]
    gold_pairs, ai_pairs = pairs(gold_groups), pairs(ai_groups)
    right = gold_pairs & ai_pairs
    out = {"pair_precision": len(right) / len(ai_pairs) if ai_pairs else 1.0,
           "pair_recall": len(right) / len(gold_pairs) if gold_pairs else 1.0}
    matched = stances_right = stances_total = 0
    for g in gold_groups:
        best = max(ai_groups, key=lambda a: jaccard(set(a), set(g)), default=None)
        if best is None or jaccard(set(best), set(g)) < MATCH:
            continue
        matched += 1
        shared = set(best) & set(g)
        stances_total += len(shared)
        stances_right += sum(best[c] == g[c] for c in shared)
    out["groups_found"] = matched / len(gold_groups) if gold_groups else 1.0
    if stances_total:
        out["stance_accuracy"] = stances_right / stances_total
    return out


@suite("synthesis-one-call")
async def synthesis_one_call(cases: list[EvalCase], services: Services) -> SuiteResult:
    if services.connection is None:
        raise ValueError("the synthesis-one-call suite needs the connection service (for its gateway)")
    gold = load_connections_gold()
    gateway = services.connection.gateway
    scores: dict[str, list[float]] = {}
    details: list[str] = []

    def add(name: str, value: float) -> None:
        scores.setdefault(name, []).append(value)

    for case in cases:
        block = gold.get(case.name)
        if block is None:
            continue
        inputs = [as_input(p) for p in block["papers"]]
        facts = [facts_of(p) for p in block["papers"]]
        keys = [p["key"] for p in block["papers"]]
        gold_groups = [{m["claim"]: m["stance"] for m in g["members"]} for g in block["groups"]]
        for run in range(1, services.runs + 1):
            for way in WAYS:
                counting = CountingGateway(gateway)
                if way == "separate":
                    found, flags = await ConnectionService(counting).connect(block["brief"], inputs)
                    gaps = await GapService(counting).find(block["brief"], facts)
                else:
                    out = await CombinedSynthesis(counting).run(block["brief"], inputs, facts)
                    if out is None:
                        raise ValueError(f"{case.name}: only one task needs a call, nothing to combine")
                    found, flags, gaps = out.connections, out.connection_flags, out.gaps
                for name, value in score(gold_groups, found, keys).items():
                    add(f"{name}_{way}", value)
                add(f"write_up_kept_{way}", float(gaps.write_up is not None))
                add(f"studies_{way}", float(len(gaps.write_up.next_studies) if gaps.write_up else 0))
                add(f"groups_{way}", float(len(found)))
                add(f"calls_{way}", float(counting.calls))
                details += [f"{case.name} · run {run} · {way} · {f}" for f in flags + gaps.flags]
                if run == 1 and gaps.write_up is not None:
                    details.append(f"{case.name} · {way} · write-up: {gaps.write_up.summary[:160]}")
    if not scores:
        raise ValueError("no reviewed connection labels for these cases")
    metrics = {k: round(sum(v) / len(v), 3) for k, v in sorted(scores.items())}
    metrics["runs"] = float(services.runs)
    return metrics, details
