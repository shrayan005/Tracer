"""
Shared pieces of text extraction (integration layer): the Section shape, text clean-up,
and turning headings into section kinds.

Every extractor (JATS XML, PDF; later GROBID) returns the same Extraction, so the service
doesn't care where the text came from.
"""

import re
from dataclasses import dataclass, field


@dataclass
class Section:
    kind: str                  # abstract / introduction / methods / results / discussion / conclusion /
                               # limitations / references / backmatter / front / table / caption / other
    title: str | None          # the heading as written in the paper
    text: str


@dataclass
class Extraction:
    sections: list[Section] = field(default_factory=list)
    page_count: int | None = None


# Heading words -> section kind. Policy as data: first match wins, so the order matters:
# "Results and Discussion" -> results, "Discussion and Conclusions" -> discussion,
# "Conclusions and limitations" -> limitations.
EXACT_TITLES = {"summary": "abstract"}    # only a heading that is exactly "Summary" is an abstract
KIND_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("abstract", ("abstract",)),
    ("references", ("references", "bibliography", "literature cited")),
    ("limitations", ("limitation",)),
    ("results", ("result", "findings")),
    ("discussion", ("discussion",)),
    ("conclusion", ("conclusion", "concluding")),
    ("methods", ("method", "materials", "participants", "subjects", "protocol", "procedure",
                 "study design", "experimental", "data collection", "statistical analys", "measurement")),
    ("introduction", ("introduction", "background")),
    ("backmatter", ("acknowledg", "funding", "disclosure", "conflict", "author contribution", "ethics",
                    "data availability", "declaration", "supplementary", "supporting information",
                    "abbreviation")),
]
# CS/engineering papers often have no "Results" heading: "Experiments", "Evaluation & Discussion", "Ablation
# Study". Used ONLY for a paper that has no results section at all: in a medical paper "Outcome evaluation"
# or "Performance tests" are methods sub-headings (measured 26 Nov 2026: 3 of 12 stored papers had no results
# section because of this; their results were labelled methods / discussion).
RESULTS_FALLBACK = ("evaluation", "experiments", "ablation", "performance", "comparison with")
# A main heading the PDF converter missed (set in body font, so no '#'): a short NUMBERED line that is exactly a
# section name, e.g. "4. Results and Discussion" (measured: one paper lost its whole body to the introduction).
# Exact names only, so a numbered list item like "1. Participants were ..." is never taken for a heading.
PLAIN_HEADING = re.compile(
    r"^\s*(?:\d{1,2}|[IVX]{1,4})\.?\s+((?:introduction|background|materials and methods|methods?|methodology|"
    r"experiments?|evaluation|results?|results and discussion|discussion|conclusions?|"
    r"conclusions? and future work|limitations|references)\s*)$", re.IGNORECASE)
# "2.1. Methods", "2.5.Methods", "II. Methods", "iv) Methods" -> "Methods". A Roman numeral needs a
# "." / ")" / space after it, otherwise the "I" of "INTRODUCTION" would be removed as a numeral.
NUMBERING = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?\s*|[ivxlc]+[.)]\s*|[ivxlc]+\s+)(?=[A-Za-z])", re.IGNORECASE)
HTML_TAG = re.compile(r"</?(mark|sup|sub|span|b|i|em|strong|u)(\s[^>]*)?>", re.IGNORECASE)
MARKDOWN_MARKS = re.compile(r"[*_`#]")
# A decimal point set in an italic or bold font (LaTeX papers: numbers in math mode) becomes Markdown emphasis
# around the point alone: "91 _._ 3%" (measured 24 Nov 2026: answers then failed the number check)
DECIMAL_MARK = re.compile(r"(\d)\s*(?:_{1,2}|\*{1,2})([.,·])(?:_{1,2}|\*{1,2})\s*(\d)")
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")                       # "**58.05**" -> "58.05"
ITALIC = re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")     # "_et al._" -> "et al." (not snake_case)
# Measured 24 Nov 2026 on every stored section (12 documents), see repair notes in clean_text:
PICTURE_TEXT = re.compile(r"<!--\s*Start of picture text\s*-->.*?<!--\s*End of picture text\s*-->", re.S)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
POWER_OF_TEN = re.compile(r"\b10\s*_([−-])_\s*(\d+)")                       # "10_−_4" -> "10^-4"
SYMBOL_ITALIC = re.compile(r"_([−+<>=≤≥≈∈×·±])_")                            # "P _<_ 0.05" -> "P < 0.05"
SPLIT_HYPHEN = re.compile(r"\b([A-Za-z]{2,})- (?!(?:and|or|nor|to|as|but)\b)([a-z]{2,})")   # "meta- analysis"
# Old PLOS PDFs (Advent fonts): their symbol font's map is wrong, so "±" comes out as "6" and "<" as ",".
# Only repaired in a document that shows the damage (numbers with TWO decimal points, or "Mean6SD"):
# measured, those appear in the 2 damaged PDFs (22 and 29 times) and in none of the other 10.
LOST_PLUS_MINUS = re.compile(r"(?<![\d.])(\d+)\.(\d+6\d+\.\d+)(?![\d.])")
MEAN_SD = re.compile(r"\b(Mean|M) ?6 ?(SD|SE|SEM)\b")
LOST_LESS_THAN = re.compile(r"(?<=[\s(]),(?=\d)")                          # "lasting ,45 min" -> "<45 min"
DAMAGE_SIGNS = 3
HEADING = re.compile(r"^#{1,6}\s+(.*)$")


def repair_numbers(text: str) -> str:
    """'91 _._ 3%' -> '91.3%' (a decimal point in an italic/bold font). Also used by the grounding checks, so
    passages stored before this repair still match the numbers an answer gives."""
    return DECIMAL_MARK.sub(lambda m: f"{m[1]}{',' if m[2] == ',' else '.'}{m[3]}", text)


def repair_symbol_font(text: str) -> str:
    """A whole document's text: repair the lost "±" and "<" of a damaged symbol font, ONLY if the document shows
    that damage (see LOST_PLUS_MINUS). Integers stay as they are ("4167y" = 41 ± 7 y, or a real 4167?)."""
    if len(LOST_PLUS_MINUS.findall(text)) < DAMAGE_SIGNS and not MEAN_SD.search(text):
        return text
    text = MEAN_SD.sub(lambda m: f"{m[1]} ± {m[2]}", text)
    text = LOST_PLUS_MINUS.sub(lambda m: _split_plus_minus(m[1], m[2]), text)
    return LOST_LESS_THAN.sub("<", text)


def _split_plus_minus(whole: str, rest: str) -> str:
    """'38' + '2761.80' -> '38.27 ± 1.80'. The '6' that was a '±' can sit at several places: prefer the split
    where both numbers have the same number of decimals (a table's mean and SD do), else the first one."""
    splits = [(rest[:i], rest[i + 1:]) for i, ch in enumerate(rest) if ch == "6" and i > 0
              and re.fullmatch(r"\d+\.\d+", rest[i + 1:])]
    if not splits:
        return f"{whole}.{rest}"
    same = [(a, b) for a, b in splits if len(a) == len(b.split(".")[1])]
    a, b = (same or splits)[0]
    return f"{whole}.{a} ± {b}"


def plain_emphasis(text: str) -> str:
    """Drop Markdown bold/italic marks (they are noise in a passage: the LLM and the reader see '58.05')."""
    return ITALIC.sub(lambda m: m[1], BOLD.sub(lambda m: m[1], text))


def clean_text(text: str) -> str:
    """Remove leftover HTML formatting tags and emphasis marks, repair decimal points, squeeze blank lines
    (Markdown tables are kept)."""
    text = PICTURE_TEXT.sub("", text)              # text OCR'd from inside figures: garbage like "¼ SjAi� Bij"
    text = LINE_BREAK.sub(" ", HTML_COMMENT.sub("", text))    # "<br>" inside table cells
    text = POWER_OF_TEN.sub(lambda m: f"10^-{m[2]}", text)
    text = SYMBOL_ITALIC.sub(lambda m: m[1], repair_numbers(HTML_TAG.sub("", text)))
    text = SPLIT_HYPHEN.sub(lambda m: f"{m[1]}-{m[2]}", plain_emphasis(text))
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def clean_heading(text: str) -> str:
    """'## **2.1. Participants** ' -> 'Participants'"""
    text = MARKDOWN_MARKS.sub("", HTML_TAG.sub("", text)).strip()
    return NUMBERING.sub("", text).strip(" :.")


def classify(title: str | None, fallback: bool = False) -> str | None:
    """Heading -> section kind, or None if it names no known section (e.g. 'EMG analysis').
    `fallback`: also take the RESULTS_FALLBACK words as results (for a paper with no results section)."""
    name = (title or "").lower().strip()
    if name in EXACT_TITLES:
        return EXACT_TITLES[name]
    for kind, words in KIND_WORDS:
        if fallback and kind == "results":
            words = words + RESULTS_FALLBACK
        if any(word in name for word in words):
            return kind
    return None


# Accepted manuscripts print a line number on every line; the PDF converter keeps them as list items:
# "- 20 This study examines ... 16-h fasting" / "- 21 window daily) in obese adults". Measured 26 Nov 2026: 3 of 22
# stored full texts. The numbers cut sentences (quotes fail: "claim 3: quote not found") and hide the headings
# ("- 29 Introduction"), so one paper's whole body was filed under "abstract".
LINE_NUMBERED = re.compile(r"^\s*(?:[-*]\s+)?(\d{1,4})(?:\s+(.*))?$")
MIN_NUMBERED_LINES = 20             # a real numbered list is shorter; manuscripts have hundreds
# "Rising numbers" alone is not enough: a numbered reference list (1. 2. 3.) or page-number footers rise too, and
# body lines that start with a number ("24 participants completed") would lose it. Line numbers are a RUNNING
# count: most steps are exactly +1, and they number a good share of all the text lines.
MIN_STEP_ONE_SHARE = 0.7            # of the steps between numbers in the running sequence
MIN_NUMBERED_SHARE = 0.5            # of the non-empty lines (headings excluded) that carry a running number
MAX_SEQUENCE_JUMP = 3               # a number fits the running count if it is 1..3 above the last one
                                    # (a figure or table between lines can swallow a number or two)
SECTION_NAME = re.compile(
    r"^(?:\d{1,2}\.?\s+)?(?:abstract|introduction|background|materials and methods|methods?|methodology|"
    r"results?|results and discussion|discussion|conclusions?|limitations|references|acknowledge?ments?)$",
    re.IGNORECASE)


def _running_numbers(lines: list[str]) -> set[int]:
    """Indexes of the lines whose leading number belongs to the running count: it continues the previous one
    (+1..3), or it starts a new run that the next two numbered lines continue (the count restarts on each page,
    or jumps over a figure). A number that does neither ("24 participants" between lines 117 and 118) is text."""
    numbered = [(i, int(m.group(1))) for i, line in enumerate(lines) if (m := LINE_NUMBERED.match(line))]

    def follows(a: int, b: int) -> bool:
        return 0 < b - a <= MAX_SEQUENCE_JUMP

    fitting: set[int] = set()
    last: int | None = None
    for k, (i, n) in enumerate(numbered):
        ahead = [b for _, b in numbered[k + 1:k + 3]]
        starts_run = len(ahead) == 2 and follows(n, ahead[0]) and follows(ahead[0], ahead[1])
        if (last is not None and follows(last, n)) or starts_run:
            fitting.add(i)
            last = n
    return fitting


def _is_line_numbered(lines: list[str], fitting: set[int]) -> bool:
    """Many running numbers, mostly +1, on at least half the text lines (headings and table rows aside):
    page-number footers are one line per page, a reference list is a small part of the paper."""
    if len(fitting) < MIN_NUMBERED_LINES:
        return False
    numbers = [int(LINE_NUMBERED.match(lines[i]).group(1)) for i in sorted(fitting)]
    step_one = sum(b - a == 1 for a, b in zip(numbers, numbers[1:]))
    if step_one < MIN_STEP_ONE_SHARE * (len(numbers) - 1):
        return False
    text_lines = sum(1 for line in lines if line.strip() and not line.strip().startswith(("#", "|")))
    return len(fitting) >= MIN_NUMBERED_SHARE * text_lines


def strip_line_numbers(markdown: str) -> str:
    """Remove manuscript line numbers, join the lines they split into paragraphs, and turn a numbered line that is
    just a section name into a heading. Only for a document that IS line-numbered (a long running count, mostly
    +1, on a good share of the lines), and only the numbers that fit that count are removed."""
    lines = markdown.splitlines()
    is_numbered = _running_numbers(lines)
    if not _is_line_numbered(lines, is_numbered):
        return markdown
    out: list[str] = []
    joining = False                     # the last output line is numbered text that the next one continues
    for i, line in enumerate(lines):
        if i not in is_numbered:
            if line.strip() and not line.strip().startswith("#"):
                joining = False         # real unnumbered text (a table, a caption) ends the paragraph
                out.append(line)
            elif line.strip().startswith("#") and line.strip("# ").strip():
                joining = False
                out.append(line)
            continue                    # blank lines and empty "###" markers between numbered lines are noise
        text = (LINE_NUMBERED.match(line).group(2) or "").strip()
        if not text:
            continue
        name = MARKDOWN_MARKS.sub("", text).strip()             # "**Results**" (bold) is still a heading
        if SECTION_NAME.match(name):
            out += ["", f"## {name}", ""]
            joining = False
        elif joining:
            out[-1] = f"{out[-1]} {text}"
        else:
            out.append(text)
            joining = True
    return "\n".join(out)


def split_markdown(markdown: str) -> list[Section]:
    """
    Cut Markdown at its headings. A heading that names no known section ('EMG analysis') is a
    sub-heading: it stays INSIDE the section before it (methods), so sub-sections keep their parent.
    Text before the first known heading (title, authors, journal) becomes kind "front".
    A paper that ends up with NO results section is cut again with the RESULTS_FALLBACK words.
    """
    markdown = repair_symbol_font(markdown)       # needs the WHOLE document to judge the damage
    markdown = strip_line_numbers(markdown)       # also needs the whole document (is it line-numbered?)
    sections = _split(markdown)
    if not any(s.kind == "results" for s in sections):
        again = _split(markdown, fallback=True)
        if any(s.kind == "results" for s in again):
            return again
    return sections


def _heading_of(line: str) -> str | None:
    """The heading a line holds: a Markdown '#' heading, or a numbered main heading set as plain text."""
    match = HEADING.match(line)
    if match:
        return match.group(1)
    plain = PLAIN_HEADING.match(MARKDOWN_MARKS.sub("", line))
    return plain.group(1) if plain else None


def _split(markdown: str, fallback: bool = False) -> list[Section]:
    sections: list[Section] = []
    kind, title, lines = "front", None, []

    def flush() -> None:
        text = clean_text("\n".join(lines))
        if text:
            sections.append(Section(kind, title, text))

    for line in markdown.splitlines():
        raw = _heading_of(line)
        if raw is None:
            lines.append(line)
            continue
        heading = clean_heading(raw)
        # a "heading" starting in lower case is a figure line or a wrapped heading's 2nd line set in bold
        # ("the proposed RPFRR method for a normal brain MRI."), never a new section: measured, it split a results
        new_kind = None if heading[:1].islower() else classify(heading, fallback)
        if new_kind is None and kind != "front":
            lines.append(f"### {heading}")
            continue
        flush()
        kind, title, lines = new_kind or "front", heading or None, []
    flush()
    return sections
