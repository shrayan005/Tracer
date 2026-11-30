"""
A finished draft as a file to download (presentation layer): Markdown and Word (.docx).

Pure functions (no database, no LLM), following the contract's rendering rules, the same as the web UI:
    title -> "Draft: check before you use it" -> lead paragraph -> each section (heading, its parts as ONE
    paragraph) -> "Checks" (every flagged sentence with its flags: never hidden) -> "References"
A claim ends with its citation label, e.g. "(Brose et al., 2003)"; a transition has none. A flagged sentence
gets a ⚠ marker and a number that points into the Checks list.
"""

import io

from docx import Document

from app.domain.schemas import DraftInfo, DraftPart

NOTE = ("Draft: check before you use it. Each sentence cites a passage that code checked, but an AI wrote "
        "it: read the sources before you rely on it or hand it in.")


def _sentence(part: DraftPart, flag_number: int | None) -> str:
    """'Creatine helped (Brose et al., 2003). ⚠[1]' (the label goes before the full stop if there is one)."""
    text = part.text.strip()
    if part.citation is not None:
        end = text[-1] if text and text[-1] in ".!?" else ""
        text = f"{text[:-1] if end else text} {part.citation.label}{end or '.'}"
    return f"{text} ⚠[{flag_number}]" if flag_number is not None else text


def _paragraphs(draft: DraftInfo) -> tuple[str, list[tuple[str, str, str]], list[tuple[int, str, list[str]]]]:
    """(lead text, [(heading, paragraph, removed note)], [(flag number, sentence, flags)]): what both formats show."""
    checks: list[tuple[int, str, list[str]]] = []

    def paragraph(parts: list[DraftPart]) -> str:
        out = []
        for part in parts:
            number = None
            if part.flags:
                number = len(checks) + 1
                checks.append((number, part.text.strip(), list(part.flags)))
            out.append(_sentence(part, number))
        return " ".join(out)

    lead = paragraph(draft.lead)
    sections = []
    for s in draft.sections:
        removed = (f"{s.removed} sentence{'s' if s.removed != 1 else ''} removed here: "
                   "still failed the check after a rewrite.") if s.removed else ""
        sections.append((s.heading, paragraph(s.parts), removed))
    return lead, sections, checks


def _title(draft: DraftInfo) -> str:
    return draft.title or (draft.outline.title if draft.outline else None) or f"Draft {draft.id}"


def to_markdown(draft: DraftInfo) -> str:
    lead, sections, checks = _paragraphs(draft)
    out = [f"# {_title(draft)}", "", f"> **{NOTE}**", ""]
    if lead:
        out += [lead, ""]
    for heading, text, removed in sections:
        out += [f"## {heading}", ""]
        if text:
            out += [text, ""]
        if removed:
            out += [f"_{removed}_", ""]
    if checks:
        out += ["## Checks", "", "Sentences marked ⚠ were kept, but code found something to check:", ""]
        out += [f"{n}. ⚠ \"{text}\": {'; '.join(flags)}" for n, text, flags in checks] + [""]
    out += ["## References", ""]
    out += [f"- {ref}" for ref in draft.references] or ["_No papers cited._"]
    return "\n".join(out) + "\n"


def to_docx(draft: DraftInfo) -> bytes:
    lead, sections, checks = _paragraphs(draft)
    doc = Document()
    doc.add_heading(_title(draft), level=0)
    doc.add_paragraph().add_run(NOTE).bold = True
    if lead:
        doc.add_paragraph(lead)
    for heading, text, removed in sections:
        doc.add_heading(heading, level=1)
        if text:
            doc.add_paragraph(text)
        if removed:
            doc.add_paragraph().add_run(removed).italic = True
    if checks:
        doc.add_heading("Checks", level=1)
        doc.add_paragraph("Sentences marked ⚠ were kept, but code found something to check:")
        for n, text, flags in checks:
            doc.add_paragraph(f"[{n}] ⚠ \"{text}\": {'; '.join(flags)}")
    doc.add_heading("References", level=1)
    for ref in draft.references or ["No papers cited."]:
        paragraph = doc.add_paragraph(style="List Bullet")
        # references mark the venue in Markdown italics (*Journal*): real italics in Word, not asterisks
        for i, piece in enumerate(ref.split("*")):
            if piece:
                paragraph.add_run(piece).italic = i % 2 == 1
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
