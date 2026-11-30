"""Draft export (Markdown and Word): the contract's rendering rules. Pure functions: no database, no LLM."""

import io
from datetime import datetime, timezone

from docx import Document

from app.domain.schemas import Citation, DraftBrief, DraftInfo, DraftPart, DraftSection
from app.presentation.draft_export import to_docx, to_markdown

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)


def cite(label="(Brose et al., 2003)") -> Citation:
    return Citation(paper_id=1, rank=1, label=label, section="results", quote="strength rose", chunk_id=9)


def make_draft(**kw) -> DraftInfo:
    fields = dict(
        id=12, topic_id=119, status="done", brief=DraftBrief(), title="Creatine in Older Adults!",
        lead=[DraftPart(text="Creatine helps older adults build strength.", citation=cite())],
        sections=[
            DraftSection(key="s1", heading="Muscle strength", removed=2, parts=[
                DraftPart(text="Leg press strength rose by 10%.", citation=cite()),
                DraftPart(text="Other trials agree.", kind="transition"),
                DraftPart(text="Lean mass rose by 1.3 kg", citation=cite("(Smith & Lee, 2010)"),
                          flags=["number 1.3 not found in the passage"]),
            ]),
            DraftSection(key="s2", heading="Safety", parts=[DraftPart(text="No harm was seen.", citation=cite())]),
        ],
        references=["Brose, A. (2003). Creatine in older adults. J Geront.", "Smith, J., & Lee, K. (2010). Lean mass."],
        created_at=NOW, updated_at=NOW)
    return DraftInfo(**{**fields, **kw})


def test_markdown_follows_the_rendering_rules():
    md = to_markdown(make_draft())
    lines = md.splitlines()
    assert lines[0] == "# Creatine in Older Adults!"
    assert "Draft: check before you use it" in lines[2]                    # always shown, right below the title
    assert md.index("Creatine helps older adults build strength (Brose et al., 2003).") < md.index("## Muscle")
    assert ("Leg press strength rose by 10% (Brose et al., 2003). Other trials agree. "
            "Lean mass rose by 1.3 kg (Smith & Lee, 2010). ⚠[1]") in md          # one paragraph per section
    assert "2 sentences removed here" in md
    assert '1. ⚠ "Lean mass rose by 1.3 kg": number 1.3 not found in the passage' in md   # flags never hidden
    assert md.index("## Checks") < md.index("## References")
    assert md.rstrip().endswith("- Smith, J., & Lee, K. (2010). Lean mass.")


def test_a_transition_has_no_citation_and_a_clean_draft_has_no_checks():
    draft = make_draft(lead=[], sections=[DraftSection(key="s1", heading="Intro", parts=[
        DraftPart(text="First, some background.", kind="transition")])], references=[])
    md = to_markdown(draft)
    assert "First, some background.\n" in md and "## Checks" not in md and "⚠" not in md
    assert "_No papers cited._" in md


def test_docx_has_the_title_note_sections_checks_and_references():
    doc = Document(io.BytesIO(to_docx(make_draft())))
    texts = [p.text for p in doc.paragraphs]
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith(("Heading", "Title"))]
    assert headings == ["Creatine in Older Adults!", "Muscle strength", "Safety", "Checks", "References"]
    assert any(t.startswith("Draft: check before you use it") for t in texts)
    assert any("(Smith & Lee, 2010). ⚠[1]" in t for t in texts)
    assert any("number 1.3 not found" in t for t in texts)
    assert texts[-2:] == ["Brose, A. (2003). Creatine in older adults. J Geront.",
                          "Smith, J., & Lee, K. (2010). Lean mass."]
