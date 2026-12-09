"""
Reading-batch suite (Read v2, 4 Dec 2026): are abstract-only papers read as well 3 to a call as one per call?

The same papers (from the abstract only) are read three times: one call each (A), one call each AGAIN (A2: the
model's own run-to-run noise) and batched (B). Batching passes if B differs from A no more than A2 differs from A:

    quotes_found_*     share of quotes found in the paper's own abstract (a quote copied from a neighbour fails)
    facts_agree_*      appraisal facts equal to A's (A2 = the noise floor)
    claim_overlap_*    claims matching A's (stability.claim_overlap)
    calls_*            LLM calls each way

batched_short (8 Dec 2026, READ_ABSTRACT_BATCH_MAX_CHARS): batched like B, but only abstracts at or under a length
limit share a call (the setting's value, or the median abstract length of these papers when it is 0), so about half
are read alone. Its claims are compared with A on the same papers, like B.
"""

import statistics


from app.evals.cases import EvalCase
from app.evals.reading_eval import distinct_quotes, found
from app.evals.runner import Services, SuiteResult, suite
from app.evals.stability import FACTS, claim_overlap, fact_values
from app.config import get_settings
from app.services.analysis_service import MIN_ABSTRACT_CHARS
from app.services.reading_service import ReadingService

MAX_PAPERS = 12
BATCH = 3


class CountingGateway:
    """The gateway, counting structured calls (to compare calls per way)."""

    def __init__(self, gateway):
        self.gateway, self.calls = gateway, 0

    async def complete_structured(self, *args, **kwargs):
        self.calls += 1
        return await self.gateway.complete_structured(*args, **kwargs)


@suite("reading-batch")
async def reading_batch(cases: list[EvalCase], services: Services) -> SuiteResult:
    if services.reader is None:
        raise ValueError("the reading-batch suite needs the reading service")
    picked = [p for case in cases for p in case.papers
              if len((p.paper.abstract or "").strip()) >= MIN_ABSTRACT_CHARS][:MAX_PAPERS]
    if not picked:
        raise ValueError("no case papers with an abstract")
    papers = {i: p.paper for i, p in enumerate(picked)}
    lengths = [len((p.abstract or "").strip()) for p in papers.values()]
    limit = get_settings().read_abstract_batch_max_chars or int(statistics.median(lengths))
    ways = {"single": (1, 0), "single_again": (1, 0), "batched": (BATCH, 0), "batched_short": (BATCH, limit)}
    readings, calls, details = {}, {}, []
    details.append(f"batched_short: abstracts of at most {limit} characters share a call "
                   f"({sum(n <= limit for n in lengths)} of {len(lengths)} papers)")
    for way, (size, max_chars) in ways.items():
        gateway = CountingGateway(services.reader.gateway)
        reader = ReadingService(gateway, max_parallel=services.reader.max_parallel, abstract_batch=size,
                                batch_max_chars=max_chars)
        readings[way], warnings = await reader.read(papers)
        calls[way] = gateway.calls
        details += [f"{way}: {w}" for w in warnings]

    metrics: dict[str, float] = {"papers": float(len(picked))}
    for way in ways:
        hits = asked = 0
        for i, paper in papers.items():
            r = readings[way].get(i)
            if r is None or r.analysis is None:
                continue
            quotes = distinct_quotes(r.summary, r.analysis)
            missed = [q for q in quotes if not found(q, paper.abstract or "")]
            hits, asked = hits + len(quotes) - len(missed), asked + len(quotes)
            details += [f'{way} · {paper.title[:60]}: quote NOT found: "{q[:80]}"' for q in missed]
        metrics[f"quotes_found_{way}"] = round(hits / asked, 3) if asked else 0.0
        metrics[f"claims_{way}"] = float(sum(len(r.analysis.analysis.claims) for r in readings[way].values()
                                             if r.analysis is not None))
        metrics[f"failures_{way}"] = float(len(papers) - len(readings[way]))
        metrics[f"calls_{way}"] = float(calls[way])
    metrics["short_limit_chars"] = float(limit)
    for way in ("single_again", "batched", "batched_short"):
        same = total = 0
        overlaps = []
        for i in papers:
            a, b = readings["single"].get(i), readings[way].get(i)
            if a is None or b is None or a.analysis is None or b.analysis is None:
                continue
            fa, fb = fact_values(a.analysis), fact_values(b.analysis)
            differ = [f for f in FACTS if fa[f] != fb[f]]
            same, total = same + len(FACTS) - len(differ), total + len(FACTS)
            empty = not a.analysis.analysis.claims and not b.analysis.analysis.claims
            overlaps.append(1.0 if empty else claim_overlap(a.analysis, b.analysis))
            if differ:
                details.append(f"{way} · {papers[i].title[:60]}: facts differ from single: "
                               + ", ".join(f"{f} {fa[f]} -> {fb[f]}" for f in differ))
        metrics[f"facts_agree_{way}"] = round(same / total, 3) if total else 0.0
        metrics[f"claim_overlap_{way}"] = round(sum(overlaps) / len(overlaps), 3) if overlaps else 0.0
    return metrics, details
