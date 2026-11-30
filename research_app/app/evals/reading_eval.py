"""
Reading suite (cost cut, 26 Nov 2026): OLD summary + analysis (2 calls per paper) vs NEW reading (1 call), on the
SAME frozen full texts. No gold labels needed: the new way must be at least as grounded and agree with the old.

    quotes      share of DIFFERENT quotes found in the paper (summary findings + claims, each counted once)
    facts       appraisal facts (sample size, sex, duration + 7 checklist items) equal to the old analysis
    claims      claim overlap with the old analysis (stability.claim_overlap: same direction, similar words)
    failures    papers whose call failed (no result), old vs new
    cost        tokens per purpose come from llm_calls in the scorecard: "summarize" + "analyze" vs "read"

Only papers WITH full text are used (that is where the two calls overlap most), at most MAX_PAPERS.
Note: the old analysis itself flips some facts between runs (stability eval), so ~90% agreement is the bar,
not 100%.
"""

from app.domain.schemas import NO_RESULT
from app.evals.cases import EvalCase
from app.evals.runner import Services, SuiteResult, suite
from app.evals.stability import FACTS, claim_overlap, fact_values
from app.services.grounding import quote_found

MAX_PAPERS = 10


def distinct_quotes(summary, analyzed) -> set[str]:
    """Every DIFFERENT quote a side gave for its results (summary findings + claims), counted once each: in the new
    way the findings ARE the claims, so counting flags would count one missed quote twice. "" = a finding without
    a quote (a miss)."""
    findings = [f for f in (summary.summary.key_findings if summary.summary else []) if f.statement != NO_RESULT]
    quotes = {f.quote or "" for f in findings}                  # NO_RESULT: code's placeholder, not a quote
    return quotes | {c.quote for c in analyzed.analysis.claims}


def found(quote: str, source: str) -> bool:
    return bool(quote.strip()) and quote_found(quote, source)


@suite("reading")
async def reading(cases: list[EvalCase], services: Services) -> SuiteResult:
    if services.summarizer is None or services.reader is None:
        raise ValueError("the reading suite needs the summary and reading services")
    picked = [(case, p) for case in cases for p in case.papers if p.sections][:MAX_PAPERS]
    details: list[str] = []
    hits = {"old": 0, "new": 0}
    asked = {"old": 0, "new": 0}
    failures = {"old": 0, "new": 0}
    facts_same = facts_total = 0
    overlaps: list[float] = []
    claims = {"old": 0, "new": 0}

    for case, p in picked:
        papers, texts = {p.key: p.paper}, {p.key: p.text()}
        # one paper at a time and old before new: gentle on free-tier rate limits
        summaries, w1 = await services.summarizer.summarize(case.brief, papers, texts)
        analyses, w2 = await services.analysis.analyze(papers, texts)
        readings, w3 = await services.reader.read(papers, texts)
        details += [f"{case.name}: {w}" for w in w1 + w2 + w3]

        old_s, old_a = summaries.get(p.key), analyses.get(p.key)
        new = readings.get(p.key)
        if old_s is None or old_a is None:
            failures["old"] += 1
        if new is None or new.analysis is None:
            failures["new"] += 1
        if old_s is None or old_a is None or new is None or new.analysis is None:
            details.append(f"{case.name} · {p.label}: skipped in the comparison (a call failed)")
            continue

        source = f"{(p.paper.abstract or '').strip()}\n\n{texts[p.key].source}"   # what the services check against
        for side, s, a in (("old", old_s, old_a), ("new", new.summary, new.analysis)):
            quotes = distinct_quotes(s, a)
            missed = [q for q in quotes if not found(q, source)]
            hits[side] += len(quotes) - len(missed)
            asked[side] += len(quotes)
            claims[side] += len(a.analysis.claims)
            details += [f'{case.name} · {p.label}: {side} quote NOT found: "{q[:90]}"' for q in missed]

        old_f, new_f = fact_values(old_a), fact_values(new.analysis)
        differ = [f for f in FACTS if old_f[f] != new_f[f]]
        facts_same += len(FACTS) - len(differ)
        facts_total += len(FACTS)
        both_empty = not old_a.analysis.claims and not new.analysis.analysis.claims
        overlap = 1.0 if both_empty else claim_overlap(old_a, new.analysis)   # "no result of its own" twice = agree
        overlaps.append(overlap)
        details.append(f"{case.name} · {p.label}: claims {len(old_a.analysis.claims)} -> "
                       f"{len(new.analysis.analysis.claims)}, overlap {overlap:.2f}"
                       + (f", facts differ: {', '.join(f'{f} {old_f[f]} -> {new_f[f]}' for f in differ)}"
                          if differ else ", facts all equal"))

    def share(a: int, b: int) -> float:
        return round(a / b, 3) if b else 0.0

    metrics = {
        "papers": len(picked),
        "compared": len(overlaps),
        "failures_old": failures["old"],
        "failures_new": failures["new"],
        "quotes_found_old": share(hits["old"], asked["old"]),
        "quotes_found_new": share(hits["new"], asked["new"]),
        "facts_agree": share(facts_same, facts_total),
        "claim_overlap": round(sum(overlaps) / len(overlaps), 3) if overlaps else 0.0,
        "claims_old": claims["old"],
        "claims_new": claims["new"],
    }
    return metrics, details
