"""
Findings of non-experimental papers (9 Dec 2026): does READING_DESCRIPTIVE_FINDINGS give surveys, policy analyses,
reviews and descriptive papers claims, without changing what experiments get?

    python -m app.evals.findings_eval                  # 8 non-experimental + 4 experimental stored papers
    python -m app.evals.findings_eval --papers 6 --controls 3

Why: Docker topic 7 ("india nepal trade relationship"): 7 of 10 papers got NO claim, so connections, shared
limitations and ideas had almost nothing to build on.

The same papers are read from their ABSTRACT (cheap; every quote can be checked against it) with the reading
prompt OFF (today's) and ON (+ the descriptive-findings rule). LLM calls: 2 per paper.

    with_claims    papers that got at least one claim (the point of the rule: up for non-experimental papers)
    claims         claims in all
    quotes_found   share of claim quotes found in the abstract (the rule must not make the model invent)
    other          share of claims with direction "other" (descriptive findings)
    overlap        experiments only: claim overlap ON vs OFF, next to OFF vs OFF AGAIN (the model's own noise)

Writes evals/results/<time>-findings.md.
"""

import argparse
import asyncio
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from app.common.logging import setup_logging
from app.evals.stability import claim_overlap
from app.repositories.models import Paper, TopicPaper
from app.repositories.paper_repository import to_record
from app.repositories.session import session_scope
from app.services.analysis_service import reading_prompt
from app.services.grounding import quote_found
from app.services.reading_service import ReadingService

DESCRIPTIVE = ("narrative_review", "cross_sectional", "qualitative", "case_report", "theoretical", "other")
EXPERIMENTAL = ("randomized_trial", "non_randomized_trial", "lab_experiment", "single_arm_trial")
MIN_ABSTRACT = 600            # a short abstract has no findings to find either way
RESULTS = Path("evals/results")


async def pick(types: tuple[str, ...], n: int) -> list:
    """n stored papers of these study types with a real abstract, one per paper, newest topics first."""
    async with session_scope() as session:
        rows = (await session.execute(
            select(Paper, func.max(TopicPaper.topic_id).label("t"))
            .join(TopicPaper, TopicPaper.paper_id == Paper.id)
            .where(TopicPaper.study_type.in_(types), TopicPaper.rank.is_not(None),
                   func.length(Paper.abstract) >= MIN_ABSTRACT)
            .group_by(Paper.id).order_by(func.max(TopicPaper.topic_id).desc()).limit(n))).all()
    return [to_record(r.Paper) for r in rows]


def measure(papers: dict, readings: dict) -> dict[str, float]:
    claims = [(k, c) for k, r in readings.items() if r.analysis for c in r.analysis.analysis.claims]
    found = sum(quote_found(c.quote, papers[k].abstract or "") for k, c in claims)
    return {"read": float(len(readings)),
            "with_claims": float(sum(bool(r.analysis and r.analysis.analysis.claims) for r in readings.values())),
            "claims": float(len(claims)),
            "quotes_found": round(found / len(claims), 3) if claims else 0.0,
            "other": round(sum(c.direction == "other" for _, c in claims) / len(claims), 3) if claims else 0.0}


async def main(n_descriptive: int, n_controls: int) -> None:
    from app.dependencies import close_resources, get_llm_gateway
    gateway = get_llm_gateway()
    groups = {"non-experimental": await pick(DESCRIPTIVE, n_descriptive),
              "experimental": await pick(EXPERIMENTAL, n_controls)}
    lines = [f"# Findings eval · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
             "Same papers, abstract only, reading prompt OFF vs ON (READING_DESCRIPTIVE_FINDINGS).", "",
             "| group | prompt | papers read | with claims | claims | quotes found | other |",
             "|---|---|---|---|---|---|---|"]
    details: list[str] = []
    try:
        for group, records in groups.items():
            papers = dict(enumerate(records))
            readings = {}
            # experiments are read OFF twice: off vs off_again is the model's own noise, the bar for off vs on
            ways = (("off", False), ("on", True)) + ((("off_again", False),) if group == "experimental" else ())
            for way, on in ways:
                reader = ReadingService(gateway, max_parallel=1, prompt=reading_prompt(on))
                readings[way], warnings = await reader.read(papers)
                details += [f"{group} {way}: {w}" for w in warnings]
                m = measure(papers, readings[way])
                lines.append(f"| {group} ({len(papers)}) | {way} | {m['read']:.0f} | {m['with_claims']:.0f} | "
                             f"{m['claims']:.0f} | {m['quotes_found']:.2f} | {m['other']:.2f} |")
            for k, paper in papers.items():
                off, on = readings["off"].get(k), readings["on"].get(k)
                if not (off and on and off.analysis and on.analysis):
                    continue
                n_off, n_on = len(off.analysis.analysis.claims), len(on.analysis.analysis.claims)
                again = readings.get("off_again", {}).get(k)
                extra = (f" · overlap on {claim_overlap(off.analysis, on.analysis):.2f}"
                         f" · off again {claim_overlap(off.analysis, again.analysis):.2f}"
                         if again and again.analysis else "")
                details.append(f"{group} · {paper.title[:70]}: claims {n_off} -> {n_on}{extra}")
                for c in on.analysis.analysis.claims if n_off == 0 else []:
                    details.append(f"    new: {c.factor} -> {c.outcome} ({c.direction}) "
                                   f"{'' if quote_found(c.quote, paper.abstract or '') else '[QUOTE NOT FOUND]'}")
    finally:
        await close_resources()
    text = "\n".join(lines + ["", "## Per paper", ""] + [f"- {d}" for d in details]) + "\n"
    print(text)
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-findings.md"
    out.write_text(text, encoding="utf-8")
    print(f"saved {out}")


if __name__ == "__main__":
    setup_logging("WARNING")
    parser = argparse.ArgumentParser(prog="app.evals.findings_eval")
    parser.add_argument("--papers", type=int, default=8, help="non-experimental papers")
    parser.add_argument("--controls", type=int, default=4, help="experimental papers (must not change)")
    args = parser.parse_args()
    asyncio.run(main(args.papers, args.controls))
