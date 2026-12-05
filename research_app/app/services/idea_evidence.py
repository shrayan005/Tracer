"""
Research ideas, step 1: the EVIDENCE LIST (code only, no LLM call).

Everything a new study could build on, already found by earlier steps, numbered so the LLM can point at it:

    G  gaps            counted by gap_service (designs, samples, sexes, durations, what is rarely reported)
    L  limitations     themes the authors of 2+ papers admit themselves (gap_service.shared_limitations)
    C  disagreements   connection groups whose papers do NOT agree (relation contradict / mixed), with the likely
                       reason the connection step gave ("why_differ")
    R  single study    a result only ONE paper reports (its claim is in no connection group): needs repeating
    F  future work     the authors' own sentences such as "future studies should ...", found by a pattern in the
                       discussion / conclusion / limitations passages (no LLM; needs the topic prepared for questions)

Why numbered ids: the LLM must say WHICH facts each idea builds on, and code can check that every id exists
(same trick as the research agent's E1.. evidence numbers).
"""

import re

from app.domain.ideas import EvidenceItem
from app.domain.reports import ResearchReport

MAX_SINGLE = 5            # single-study results listed (from the most trusted papers)
MAX_FUTURE = 8            # authors' future-work sentences listed
FUTURE_PER_PAPER = 2
FUTURE_SECTIONS = ("discussion", "conclusion", "limitations")

# Sentences in which authors say what research should come next. Measured on the 2 draft-eval topics (4 Dec 2026).
FUTURE = re.compile(
    r"\b(future (research|studies|study|work|trials?|investigations?|experiments?)"
    r"|further (research|studies|investigations?|work|trials?|experiments?)"
    r"|(should|need to|needs to|must) be (further )?(investigated|examined|explored|studied|addressed|confirmed|tested)"
    r"|warrants? (further|more|additional)"
    r"|remains? (unclear|unknown|to be (determined|established|elucidated|investigated))"
    r"|(more|additional|larger|longer)[- ](term )?(research|studies|trials|samples)"
    r"|is (still )?(needed|warranted) to)\b",
    re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[])")
MIN_SENTENCE, MAX_SENTENCE = 40, 400


def future_sentences(texts: list[str], limit: int = FUTURE_PER_PAPER) -> list[str]:
    """The first `limit` future-work sentences of one paper's passages (in reading order, without repeats:
    passages overlap by one sentence)."""
    found: list[str] = []
    for text in texts:
        for sentence in SENTENCE_END.split(" ".join(text.split())):
            sentence = sentence.strip()
            if MIN_SENTENCE <= len(sentence) <= MAX_SENTENCE and FUTURE.search(sentence) and sentence not in found:
                found.append(sentence)
                if len(found) >= limit:
                    return found
    return found


def _claim_text(label: str, claim) -> str:
    size = f", {claim.magnitude}" if claim.magnitude else ""
    return (f"Only {label} tested this: {claim.factor} -> {claim.outcome} in {claim.population} "
            f"({claim.direction}{size}).")


def build_evidence(report: ResearchReport, future: dict[int, list[str]] | None = None) -> list[EvidenceItem]:
    """The numbered evidence list for one analysed topic."""
    items: list[EvidenceItem] = []
    label_to_id = {p.in_text: p.paper_id for p in report.papers}
    labels = {p.paper_id: p.in_text for p in report.papers}

    gaps = report.gaps
    if gaps is not None:
        for i, gap in enumerate(gaps.gaps, 1):
            items.append(EvidenceItem(id=f"G{i}", kind="gap", text=gap))
        for i, shared in enumerate(gaps.shared_limitations, 1):
            items.append(EvidenceItem(
                id=f"L{i}", kind="limitation",
                text=f"The authors of {len(shared.papers)} papers admit this limitation: {shared.theme}.",
                papers=[label_to_id[x] for x in shared.papers if x in label_to_id]))

    n = 0
    for connection in report.connections:
        if connection.relation == "agree":
            continue
        n += 1
        reason = f" Likely reason: {connection.why_differ}" if connection.why_differ else ""
        word = "disagree" if connection.relation == "contradict" else "give mixed answers"
        finding = f" ({connection.finding})" if connection.finding else ""
        items.append(EvidenceItem(
            id=f"C{n}", kind="disagreement",
            text=f"Papers {word} on: {connection.question}{finding}.{reason}",
            papers=sorted({m.paper for m in connection.members})))

    # results in no connection group, from the most trusted papers first: "only one study says so"
    grouped = {(m.paper, m.claim) for c in report.connections for m in c.members}
    singles = []
    for p in sorted(report.papers, key=lambda p: (-p.trust.level, p.rank)):
        if p.analysis is None:
            continue
        for index, claim in enumerate(p.analysis.analysis.claims):
            if (p.paper_id, index) not in grouped and claim.direction in ("increase", "decrease", "association"):
                singles.append((p, claim))
                break                                   # one per paper: spread over papers
    for i, (p, claim) in enumerate(singles[:MAX_SINGLE], 1):
        items.append(EvidenceItem(id=f"R{i}", kind="single_study", text=_claim_text(p.in_text, claim),
                                  papers=[p.paper_id], quote=claim.quote))

    n = 0
    for paper_id, sentences in (future or {}).items():
        for sentence in sentences:
            if n >= MAX_FUTURE:
                break
            n += 1
            items.append(EvidenceItem(id=f"F{n}", kind="future_work",
                                      text=f"{labels.get(paper_id, 'A paper')} suggests: \"{sentence}\"",
                                      papers=[paper_id], quote=sentence))
    return items


def render_evidence(items: list[EvidenceItem]) -> str:
    """The evidence list as the prompt shows it: one line per item, grouped by kind."""
    titles = {"gap": "Gaps counted across the papers", "limitation": "Limitations the authors admit",
              "disagreement": "Where the papers disagree", "single_study": "Results only one paper reports",
              "future_work": "What the authors say future research should do"}
    lines: list[str] = []
    for kind, title in titles.items():
        group = [i for i in items if i.kind == kind]
        if group:
            lines.append(f"{title}:")
            lines += [f"[{i.id}] {i.text}" for i in group]
            lines.append("")
    return "\n".join(lines).strip()
