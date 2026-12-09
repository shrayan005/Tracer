"""A topic's research ideas as Markdown (GET /api/topics/{id}/ideas.md): each idea, the evidence it builds on,
the similar published work found, and the how-to guide. No LLM: rebuilt from the stored ideas."""

from app.domain.reports import ResearchReport

KIND_NAMES = {"replicate": "Repeat a result", "resolve_disagreement": "Settle a disagreement",
              "new_population": "New population", "longer_study": "Longer study", "better_method": "Better method",
              "pool_evidence": "Pool the evidence", "new_question": "New question"}


def render_ideas(report: ResearchReport) -> str:
    ideas = report.ideas
    if ideas is None:
        return ""
    labels = {p.paper_id: p.in_text for p in report.papers}
    evidence = {e.id: e for e in ideas.evidence}
    out = [f"# Research ideas: {report.topic}", "",
           f"{len(ideas.ideas)} studies suggested from {len(report.papers)} papers "
           f"({ideas.created_at:%d %b %Y}). Each builds on numbered evidence found by code; the guide is built "
           "from the papers' own facts.", ""]
    for n, idea in enumerate(ideas.ideas, 1):
        g = idea.guide
        out += [f"## {n}. {idea.title}", "",
                f"**Question:** {idea.question}  ",
                f"**Kind:** {KIND_NAMES.get(idea.kind, idea.kind)} · **Design:** {g.design_label}"
                + (f" (report with {g.reporting_guideline})" if g.reporting_guideline else ""), "",
                f"- Population: {idea.population}", f"- Intervention / factor: {idea.intervention}",
                f"- Comparison: {idea.comparison}", f"- Outcomes: {', '.join(idea.outcomes)}", "",
                f"**Why:** {idea.why}", "", "**Builds on:**", ""]
        out += [f"- [{eid}] {evidence[eid].text}" for eid in idea.based_on if eid in evidence]
        out.append("")
        out += [f"> **Check:** {f}\n" for f in idea.flags if not f.startswith("similar-work")]
        if idea.possibly_done:
            out += ["> **Possibly already done:** a published paper looks very close to this study. Read it first.", ""]
        if idea.similar:
            out += ["**Similar published work:**", ""]
            out += [f"- {w.title} ({w.year or 'n.d.'})" + (f" {w.url}" if w.url else "")
                    + f" — similarity {w.similarity:.2f}" + (" (in this topic)" if w.in_topic else "")
                    for w in idea.similar]
            out.append("")
        out += ["### How to do it", ""]
        out += [f"{i}. **{s.title}.** {s.detail}" for i, s in enumerate(g.steps, 1)]
        out.append("")
        if g.from_papers:
            out += ["**What the linked papers did:**", ""] + [f"- {x}" for x in g.from_papers] + [""]
        if g.outcomes_measured:
            out += ["**Measures they used (reuse them to compare results):**", ""]
            out += [f"- {x}" for x in g.outcomes_measured] + [""]
        if g.sample_size:
            out += [f"**Sample size:** {g.sample_size.note}", ""]
        if g.report_checklist:
            out += ["**Report what most studies here did not:**", ""] + [f"- {x}" for x in g.report_checklist] + [""]
        if g.reading:
            out += ["**Read first:** " + "; ".join(labels.get(pid, str(pid)) for pid in g.reading), ""]
    return "\n".join(out).rstrip() + "\n"
