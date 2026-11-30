"""
Reference lists in three styles for the draft writer, built by CODE from the paper's metadata (like citations.py:
the LLM never writes a reference, so it can never invent an author, a year or a DOI).

    apa       APA 7 (citations.apa, the same reference the research report shows)
    mla       MLA 9:   Smith, John A., et al. "Title." *Venue*, 2022, https://doi.org/...
    harvard   Harvard: Smith, J.A., Lee, K. and Brown, T. (2022) 'Title', *Venue*. Available at: https://doi.org/...

Missing fields are left out (no venue, no link) or marked the way each style asks ("n.d." / "no date").
Venues are in Markdown *italics*, as in citations.apa.
"""

from typing import Literal

from app.domain.schemas import PaperRecord
from app.services.citations import apa, bib_author, initials, link, split_name

HARVARD_MAX_AUTHORS = 3          # Harvard (Cite Them Right): list up to 3 authors, more -> first author et al.


def format_reference(paper: PaperRecord, style: Literal["apa", "mla", "harvard"]) -> str:
    if style == "mla":
        return mla(paper)
    if style == "harvard":
        return harvard(paper)
    return apa(paper)


def _title(paper: PaperRecord) -> str:
    """The title without a trailing full stop (a '?' or '!' is part of the title and stays)."""
    return " ".join(paper.title.split()).rstrip(".")


def _ends(text: str, mark: str) -> str:
    """Add the style's punctuation unless the title already ends with a question or exclamation mark."""
    return text if text.endswith(("?", "!")) else text + mark


def mla(paper: PaperRecord) -> str:
    """MLA 9: first author 'Family, Given', a second one 'Given Family', three or more: 'et al.'."""
    names = [a for a in paper.authors if a.strip()]
    if len(names) == 1:
        authors = bib_author(names[0])
    elif len(names) == 2:
        family, given = split_name(names[1])
        authors = f"{bib_author(names[0])}, and {f'{given} {family}' if given else family}"
    elif names:
        authors = f"{bib_author(names[0])}, et al."
    else:
        authors = ""
    parts = [authors.rstrip(".") + "."] if authors else []      # "Smith, J. A." keeps one full stop
    parts.append(f'"{_ends(_title(paper), ".")}"')
    tail = [f"*{paper.venue}*" if paper.venue else None, str(paper.year) if paper.year else None, link(paper)]
    tail = [t for t in tail if t]
    if tail:
        parts.append(", ".join(tail) + ".")
    return " ".join(parts)


def _harvard_author(name: str) -> str:
    """'John A. Smith' -> 'Smith, J.A.' (Harvard runs initials together)."""
    family, given = split_name(name)
    return f"{family}, {initials(given).replace(' ', '')}" if given else family


def harvard(paper: PaperRecord) -> str:
    names = [_harvard_author(a) for a in paper.authors if a.strip()]
    if len(names) > HARVARD_MAX_AUTHORS:
        authors = f"{names[0]} et al."
    elif len(names) > 1:
        authors = ", ".join(names[:-1]) + " and " + names[-1]
    else:
        authors = names[0] if names else ""
    year = f"({paper.year})" if paper.year else "(no date)"
    head = f"{authors} {year} '{_title(paper)}'" if authors else f"{_title(paper)} {year}"
    text = head + (f", *{paper.venue}*." if paper.venue else ".")
    if url := link(paper):
        text += f" Available at: {url}."
    return text
