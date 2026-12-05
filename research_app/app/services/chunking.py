"""
Passages for questions (step 7.6a): a paper's sections -> passages of ~1,000 characters.

A passage is what the search returns and what an answer quotes from, so it must be small enough to be
specific and big enough to hold a whole finding. Cut at sentence ends, never mid-sentence; the last
sentence of a passage is repeated at the start of the next (overlap), so a finding that spans the cut
is still whole in one of them. Pure code: unit-tested.
"""

import re
from dataclasses import dataclass

CHUNKER_VERSION = "1"            # raise it when the rules change: papers are re-indexed
TARGET, MAX = 1000, 1500         # characters per passage (a paragraph or two)
MIN_TEXT = 80                    # shorter section text is noise (a heading, a page number)
SKIP_KINDS = {"references", "front", "backmatter", "caption"}   # author lists, citations, licences, figure labels
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[\"'0-9])")


@dataclass
class Passage:
    kind: str                    # section kind: abstract, methods, results, table, ...
    title: str | None            # section title, e.g. "2.3 Statistical analysis"
    position: int                # order in the paper (0, 1, 2 ...)
    text: str


def with_header(paper_title: str | None, kind: str, section_title: str | None, text: str) -> str:
    """The text that is EMBEDDED for a passage: a short header (paper title · section) before it, so a results
    passage that never names the topic is still found by meaning ("contextual chunk headers"). The stored and
    quoted text stays the passage alone."""
    section = section_title if section_title and section_title.lower() != kind else kind
    head = " · ".join(x for x in ((paper_title or "").strip(), section) if x)
    return f"{head}\n{text}" if head else text


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_END.split(" ".join(text.split())) if s.strip()]


def split_text(text: str) -> list[str]:
    """One section's text -> passages of about TARGET characters, cut at sentence ends, 1-sentence overlap."""
    parts: list[str] = []
    current: list[str] = []
    fresh = False                                        # does `current` hold a sentence not yet in a passage?
    for sentence in sentences(text):
        while len(sentence) > MAX:                       # one huge "sentence" (a table row dump): hard cut
            parts.append(sentence[:MAX])
            sentence = sentence[MAX:]
        if fresh and len(" ".join(current)) + len(sentence) > TARGET:
            parts.append(" ".join(current))
            current = [current[-1]] if len(current[-1]) < TARGET // 2 else []   # overlap: the last sentence
        current.append(sentence)
        fresh = True
    if fresh:
        parts.append(" ".join(current))
    return parts


def semantic_split(parts: list[str], vectors: list[list[float]], cut_share: float = 0.2,
                   min_chars: int = 400, max_chars: int = MAX) -> list[str]:
    """Semantic chunking (4 Dec 2026, eval only: app/evals/chunking_eval.py): cut a section where the TOPIC changes
    instead of at ~TARGET characters. parts = the section's sentences, vectors = their embeddings (normalised).
    A cut goes between two sentences whose similarity is among the lowest `cut_share` of this section's neighbour
    pairs, once the passage has min_chars; max_chars always cuts. No overlap: a cut is meant to fall BETWEEN topics."""
    if not parts:
        return []
    sims = [sum(a * b for a, b in zip(vectors[i], vectors[i + 1])) for i in range(len(parts) - 1)]
    ordered = sorted(sims)
    low = ordered[int(cut_share * (len(sims) - 1))] if sims else 0.0
    median = ordered[len(sims) // 2] if sims else 0.0
    out, current = [], [parts[0]]
    for sentence, sim in zip(parts[1:], sims):
        size = len(" ".join(current))
        topic_change = sim <= low and sim < median          # < median: a section on ONE topic (ties) is not cut
        if (topic_change and size >= min_chars) or size + len(sentence) + 1 > max_chars:
            out.append(" ".join(current))
            current = []
        current.append(sentence)
    out.append(" ".join(current))
    return out


def chunk_paper(sections: list[tuple[str, str | None, str]], abstract: str | None) -> list[Passage]:
    """All passages of one paper. Full text when there is any; the abstract always (a paper with no full text
    is still searchable by its abstract)."""
    passages: list[Passage] = []
    has_abstract = any(kind == "abstract" for kind, _, _ in sections)
    if abstract and not has_abstract and len(abstract.strip()) >= MIN_TEXT:
        sections = [("abstract", "Abstract", abstract), *sections]
    for kind, title, text in sections:
        if kind in SKIP_KINDS or len((text or "").strip()) < MIN_TEXT:
            continue
        for part in split_text(text):
            passages.append(Passage(kind=kind, title=title, position=len(passages), text=part))
    if not passages:
        # No known heading anywhere (a report, an oddly formatted upload): ALL its text is "front". Better
        # its front text than nothing. Only papers that got zero passages change, so no index is outdated.
        for kind, title, text in sections:
            if kind == "front" and len((text or "").strip()) >= MIN_TEXT:
                for part in split_text(text):
                    passages.append(Passage(kind="other", title=title, position=len(passages), text=part))
    return passages
