"""
Grounding checks (shared by summaries and paper analysis): is what the LLM wrote really in the paper?

  quote_found()       a quote must appear in the paper: exactly (after normalising quotes, dashes,
                      Markdown and spaces), exactly ignoring spaces (words split by the PDF: "caf feine"),
                      or near-exactly (word by word, tolerating a garbled word)
  numbers_missing()   numbers the LLM wrote must appear somewhere in the paper text
"""

import re
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher

from app.integrations.extraction.sections import repair_numbers

NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
SMALL_NUMBER = 10               # "two groups" may come back as "2 groups": don't flag small integers
_PUNCT = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                        "−": "-", " ": " ", "ﬁ": "fi", "ﬂ": "fl"})   # PDF ligatures ﬁ ﬂ


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", ".")) for n in NUMBER.findall(repair_numbers(text))}


def numbers_missing(texts: list[str], source: str) -> list[str]:
    """Numbers in `texts` that do NOT appear anywhere in the source (small integers are allowed)."""
    known = _numbers(source)
    missing: list[str] = []
    for text in texts:
        for raw in NUMBER.findall(text):
            value = float(raw.replace(",", "."))
            if value in known or (value.is_integer() and value <= SMALL_NUMBER):
                continue
            missing.append(raw)
    return missing


def normalize(text: str) -> str:
    """For comparing quotes: lower case, plain quotes/dashes, no Markdown marks, single spaces."""
    text = repair_numbers(text.translate(_PUNCT)).lower()      # "91 _._ 3" -> "91.3" before marks go
    text = re.sub(r"[*_`]", "", text)          # emphasis marks are deleted: "_η_2" -> "η2" (measured 6.7)
    text = re.sub(r"[#|]", " ", text)          # headings / table bars separate words
    # "±" is often lost from a PDF ("1676  114 kcal/d", 26 Nov 2026: Gabel et al.) while the model writes it:
    # compare without it on both sides, so "1676 ± 114" and "1676  114" are the same quote
    text = text.replace("±", " ")
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"([(\[]) ", r"\1", re.sub(r" ([)\]])", r"\1", text))   # "( p = 1 )" -> "(p = 1)"
    return text.strip(" .\"'")


QUOTE_MATCH = 0.85             # word-by-word similarity needed for a near-exact quote
JOINED_MIN_CHARS = 20          # space-blind match only for real phrases: "5 mg" must not match inside "15mg"
ELLIPSIS = re.compile(r"\[\s*(?:\.\s*){3}\]|\[\s*…\s*\]|(?:\.\s*){3}|…")   # [...]  [ … ]  ...  …
MIN_PIECE_WORDS = 3            # a trimmed quote's pieces must each say something: "the ... of" proves nothing
# An ellipsis may only trim a few words out of ONE passage: the next piece must start within MAX_GAP_WORDS of
# the previous piece's end, or "were ... randomly assigned" could be built from two far-apart sentences.
MAX_GAP_WORDS = 30
# ... and what it trims must never flip the meaning: "were ... randomly assigned" vs "were not randomly assigned"
NEGATIONS = {"not", "no", "never", "neither", "nor", "without", "cannot"}
MAX_FIRST_PIECE_TRIES = 50     # a first piece that recurs ("the participants were") is retried at each place


def quote_found(quote: str, source: str) -> bool:
    """
    Exact (after normalising), or near-exact: find where the quote starts in the paper (a shared
    3-word run), then compare word by word. One garbled word in a 14-word quote still scores ~0.9;
    a paraphrase or a half-invented quote scores far lower.

    A quote trimmed with an ellipsis ("larger drop ... in the TSD condition", also "…" and "[...]") passes
    when EACH piece is found (each at least 3 words), in the paper's order, each starting within
    MAX_GAP_WORDS of the previous one's end, and the words the ellipsis left out hold no negation.
    """
    s = normalize(source)
    pieces = [normalize(p) for p in ELLIPSIS.split(quote)]
    pieces = [p for p in pieces if p]
    if not pieces:
        return False
    if len(pieces) > 1 and any(len(p.split()) < MIN_PIECE_WORDS for p in pieces):
        return False
    source_words = s.split()
    start = 0
    for _ in range(MAX_FIRST_PIECE_TRIES):                # each place the first piece occurs
        first = _find_piece(pieces[0], s, source_words, start)
        if first is None:
            return False
        if _rest_follows(pieces[1:], s, source_words, first[1]):
            return True
        start = first[0] + 1
    return False


def _rest_follows(pieces: list[str], s: str, source_words: list[str], at: int) -> bool:
    """Do the remaining pieces follow, each close after the previous one, skipping no negation?"""
    for piece in pieces:
        found = _find_piece(piece, s, source_words, at, max_start=at + MAX_GAP_WORDS)
        if found is None:
            return False
        begin, end = found
        if begin - at > MAX_GAP_WORDS or _has_negation(source_words[at:begin]):
            return False
        at = end
    return True


def _has_negation(words: list[str]) -> bool:
    for word in words:
        w = word.strip(".,;:!?()[]\"'")
        if w in NEGATIONS or w.endswith("n't"):
            return True
    return False


def _find_piece(q: str, s: str, source_words: list[str], start: int,
                max_start: int | None = None) -> tuple[int, int] | None:
    """Where one quote piece begins and ends in the source (word indexes), searching from word `start`
    (and, if given, beginning no later than word `max_start`); None if absent."""
    words = q.split()
    exact = s.find(q, len(" ".join(source_words[:start])))
    if exact >= 0:
        begin = len(s[:exact].split())
        if s[:exact] and not s[:exact].endswith(" "):     # the match starts inside a word
            begin -= 1
        return begin, begin + len(words)
    joined = _find_joined(q, source_words, start)
    if joined is not None:
        return joined
    if len(words) < 6:                                    # too short to judge fuzzily: exact only
        return None
    last = len(source_words) - 2 if max_start is None else min(len(source_words) - 2, max_start + len(words))
    starts: dict[tuple[str, ...], list[int]] = {}
    for i in range(start, last):
        starts.setdefault(tuple(source_words[i:i + 3]), []).append(i)
    best, found = 0.0, None
    for j in range(len(words) - 2):
        for i in starts.get(tuple(words[j:j + 3]), [])[:20]:
            lo = max(start, i - j)
            if max_start is not None and lo > max_start:
                continue
            window = source_words[lo: lo + len(words) + 2]
            ratio = SequenceMatcher(None, words, window).ratio()
            if ratio > best:
                best, found = ratio, (lo, lo + len(words))
    return found if best >= QUOTE_MATCH else None


def _find_joined(q: str, source_words: list[str], start: int) -> tuple[int, int] | None:
    """
    Exact, ignoring SPACES: PDFs split words at line ends ("caf feine", "signifi cantly", "en durance") and
    the LLM quotes them whole, so "caffeine ingestion" must match "caf feine ingestion". Only the spaces are
    ignored, every letter must match: a paraphrase still fails. Returns the word indexes where the match
    begins and the first word after it.
    """
    needle = q.replace(" ", "")
    if len(needle) < JOINED_MIN_CHARS:
        return None
    offsets, at = [], 0                                   # offsets[i] = where word i starts in the joined text
    for word in source_words:
        offsets.append(at)
        at += len(word)
    hay = "".join(source_words)
    pos = hay.find(needle, offsets[start] if start < len(offsets) else at)
    if pos < 0:
        return None
    begin = bisect_right(offsets, pos) - 1                # the word the match begins in
    return begin, bisect_left(offsets, pos + len(needle))  # first word starting at/after the match's end
