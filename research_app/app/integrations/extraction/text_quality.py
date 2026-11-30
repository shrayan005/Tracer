"""
Is a PDF's text layer readable? Old scanned papers often carry the PUBLISHER's own OCR from the 1990s-2000s:
there is text, so the PDF does not look scanned, but it reads like "Subjects perlornred the for-rr endurance
tests ove¡'four successíve weeks". The LLM silently corrects such words in its quotes, so EVERY quote then
fails the grounding check and the paper's facts are downgraded. Such a PDF must be OCR'd again instead.

Two signs of broken OCR, counted per word (3+ characters, with a letter):
  odd     a character that is not a letter, plain ASCII or a usual science symbol (±, °, µ, ≤, dashes, quotes),
          or a control / private-use / replacement character (U+FFFD): "ove¡r"
  inner   punctuation INSIDE a word, between two lower-case letters (any language): "sub.jects", "ove¡'four", "hï:iJ"
Mixed case ("PhySiOlOgy") is NOT counted: model names do it too ("FusionNeXt", "MedPrompt").
Any LETTER is normal (30 Nov 2026): accented letters (é ü ñ ç) in a French/German/Spanish paper made it look garbled.
Words are NFKC-normalised first, so PDF ligatures ("ﬁnal") are plain letters; French elision ("l'étude") and
English contractions ("don't") are not "inner" punctuation.

Measured 26 Nov 2026 on the 17 stored PDFs (references and tables left out, they are noisy by nature):
  the broken 1995 paper (Pasman et al.)   odd 0.050 + inner 0.045 = 0.095 (0.078 extracted afresh)
  the 16 good papers                     at most 0.016 (median ~0.004)
GARBLED_SHARE = 0.05 sits between them with room on both sides.
"""

import re
import unicodedata

GARBLED_SHARE = 0.05
MIN_WORDS = 300                 # too little text to judge (the page-count check handles near-empty PDFs)
SKIP_KINDS = {"references", "table"}

# ASCII plus the usual science symbols and typography (no-break/thin spaces, dashes, curly quotes, bullets, arrows)
_SYMBOLS = set("  °±²³µ¼½×‐‑‒–—―‘’‚‛“”„•…′″→−≈≤≥")   # NBSP, thin space, dashes
_BAD_CATEGORIES = {"Cc", "Cf", "Co", "Cs", "Cn"}     # control, format, private use, surrogate, unassigned
_INNER_PUNCT = set(".,;:'!|¡[]")   # between two LOWER-case letters (any language): "sub.jects", "ove¡'four";
                                   # not upper case: initials "A.M", table cells "Peak|Torque" are fine
_EDGES = "()[]{}.,;:\"'*_#|>-"
# an apostrophe that is language, not broken OCR: French/Italian elision ("l'étude", "qu'il") and English
# contractions ("don't", "it's")
_APOSTROPHE = re.compile(r"^(?:[^\W\d_]|qu)['’](?=[^\W\d_])|['’](?:s|t|re|ll|ve|d|m)$", re.IGNORECASE)


def _odd(word: str) -> bool:
    """A character that is neither a letter (any language: é ü ñ ç, Greek) nor ASCII nor a usual science symbol:
    "ove¡r", "hï:iJ" has "¡" / ":"; control, private-use and replacement (U+FFFD) characters are always odd."""
    for ch in word:
        if " " <= ch <= "~" or ch in _SYMBOLS:
            continue
        if ch == "\ufffd" or unicodedata.category(ch) in _BAD_CATEGORIES or not ch.isalpha():
            return True
    return False


def _inner(word: str) -> bool:
    word = _APOSTROPHE.sub("", word)
    return any(word[i] in _INNER_PUNCT and word[i - 1].islower() and word[i + 1].islower()
               for i in range(1, len(word) - 1))


def _words(texts: list[str]) -> list[str]:
    """Words of 3+ characters with a letter; NFKC first, so PDF ligatures ("ﬁnal") become plain letters."""
    words = [unicodedata.normalize("NFKC", w).strip(_EDGES) for text in texts for w in text.split()]
    return [w for w in words if len(w) >= 3 and any(c.isalpha() for c in w)]


def garbled_share(texts: list[str]) -> float:
    """Share of words that look like broken OCR (0.0 = clean); 0.0 when there are too few words to judge."""
    words = _words(texts)
    if len(words) < MIN_WORDS:
        return 0.0
    bad = sum(1 for w in words if _odd(w) or _inner(w))
    return bad / len(words)


def is_garbled(sections) -> bool:
    """Sections (anything with .kind and .text) whose text layer is too broken to quote from."""
    return garbled_share([s.text for s in sections if s.kind not in SKIP_KINDS]) >= GARBLED_SHARE
