"""
Draft templates (draft writer, outline pass 1): the standard shape of each kind of draft. Code only, no LLM.

    sections    each draft type has a fixed skeleton (a literature review: introduction, themes, agreements and
                disagreements, gaps, conclusion). Pass 2 (the LLM, draft_pipeline.py) may rename and refine it,
                but this skeleton is also the fallback when the LLM is unavailable: a draft never needs the LLM
                to have an outline
    styles      how to write for each audience and each draft type (put into the section writer's prompt)
    length      how many sentences per section and how many sections at most: the brief's fixed choices keep
                every draft within free-tier limits (one LLM call per section). "full" (a full paper draft,
                draft_longform.py) counts words instead: settings.draft_full_words over its sections, and adds a
                Discussion and an "Open problems and new ideas" section before the last one
"""

from dataclasses import dataclass

from app.domain.schemas import DraftAudience, DraftBrief, DraftLength, DraftOutline, DraftType, OutlineSection


@dataclass(frozen=True)
class Length:
    sentences: tuple[int, int]       # sentences per section (target range given to the writer)
    max_sections: int                # the LLM's refined outline is cut to this many sections
    themes: int                      # literature review: how many theme sections the template has


LENGTHS: dict[DraftLength, Length] = {"short": Length((3, 4), 5, 1),
                                      "medium": Length((5, 7), 7, 2),
                                      "long": Length((8, 10), 9, 3),
                                      # sentences: only used if a full draft's section is revised the old way
                                      "full": Length((8, 12), 10, 3)}

# A full paper draft has room to think: these go before the template's last section (its Conclusion, or a
# proposal's "Expected contribution"). Their sentences are mostly the writer's own reasoning, marked as ideas.
FULL_EXTRA = [("Discussion", "What the findings mean together: interpret them, compare the studies, and explain "
                             "why their results differ."),
              ("Open problems and new ideas", "Hypotheses, research directions and study ideas that the gaps and "
                                              "disagreements suggest, built on the papers' findings.")]

# (heading, goal) per draft type. "{themes}" marks where the literature review's theme sections go.
THEMES = [("Main findings", "What the studies found about the central question, paper by paper where useful."),
          ("How the studies were done", "Designs, participants, doses or interventions, and outcomes measured."),
          ("Specific groups and outcomes", "Results for particular groups, settings or outcomes that stand out.")]
TEMPLATES: dict[DraftType, list[tuple[str, str]]] = {
    "literature_review": [
        ("Introduction", "Introduce the topic, why it matters and what this review covers."),
        ("{themes}", ""),
        ("Agreements and disagreements", "Where the studies agree, where they contradict each other, and why."),
        ("Gaps and limitations", "What the evidence does not cover yet and the limitations the authors admit."),
        ("Conclusion", "What the evidence as a whole says, and how confident we can be.")],
    "explainer": [
        ("Why this matters", "A lead-in that makes a reader care about the question."),
        ("What the research says", "The main findings in plain words."),
        ("How sure we are", "How strong the evidence is: designs, sizes, and where studies disagree."),
        ("What it means for you", "What the findings mean in practice, without going beyond the evidence.")],
    "research_proposal": [
        ("Background", "What is already known about the topic from these papers."),
        ("Problem and gap", "What the existing studies leave open or disagree on."),
        ("Research question", "The question a new study should answer, grounded in the gap."),
        ("Proposed method", "A design for the new study, drawing on how the existing studies were done."),
        ("Expected contribution", "What answering the question would add to the evidence.")],
    "policy_brief": [
        ("Key findings", "The most important findings for a decision maker, stated plainly."),
        ("Evidence", "The studies behind the findings: designs, populations and results."),
        ("Options and implications", "What the findings suggest for policy or practice."),
        ("Limitations", "What the evidence cannot tell us, and where caution is needed.")],
}

TITLES: dict[DraftType, str] = {"literature_review": "A literature review", "explainer": "What the research says",
                                "research_proposal": "A research proposal", "policy_brief": "A policy brief"}

AUDIENCE_STYLE: dict[DraftAudience, str] = {
    "general": "Readers with no science background: plain words, short sentences, explain any technical term "
               "the first time it appears.",
    "students": "University students: clear academic prose, name the study designs, explain specialist terms briefly.",
    "experts": "Researchers in the field: precise, technical, concise; give designs, samples and effect details.",
}

TYPE_STYLE: dict[DraftType, str] = {
    "literature_review": "A literature review: formal, third person, organised by theme rather than paper by paper; "
                         "compare and connect studies.",
    "explainer": "An explainer article: engaging and direct, but every claim still comes from a study; no hype.",
    "research_proposal": "A research proposal: formal and argued; build from what is known towards the open question.",
    "policy_brief": "A policy brief: short, decision-focused sentences; findings first, then the evidence behind them.",
}


def template_outline(brief: DraftBrief, topic: str) -> DraftOutline:
    """Outline pass 1: the type's skeleton, with keys s1..sN (the brief's focus goes into the first goal)."""
    length = LENGTHS[brief.length]
    rows: list[tuple[str, str]] = []
    for heading, goal in TEMPLATES[brief.type]:
        rows += THEMES[:length.themes] if heading == "{themes}" else [(heading, goal)]
    if brief.length == "full":
        have = {h.lower() for h, _ in rows}
        rows[-1:-1] = [(h, g) for h, g in FULL_EXTRA if h.lower() not in have]
    if brief.focus:
        heading, goal = rows[0]
        rows[0] = (heading, f"{goal} Focus: {brief.focus}"[:500])
    title = f"{TITLES[brief.type]}: {topic.strip()}"[:300]
    return DraftOutline(title=title, sections=[OutlineSection(key=f"s{i}", heading=h, goal=g)
                                               for i, (h, g) in enumerate(rows, start=1)])
