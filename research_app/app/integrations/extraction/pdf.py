"""
PDF extraction with PyMuPDF + pymupdf4llm: fixes the reading order of two-column pages, marks
headings with '#', turns tables into Markdown tables. Then the Markdown is cut into sections.

LICENSE: PyMuPDF is AGPL-3.0 (or a paid Artifex licence). It is used ONLY in this file, so before
the app is opened to other users it can be replaced (e.g. by GROBID, Apache-2.0) without touching
anything else. Everything else only sees extract_pdf() -> Extraction, and locate_quote() -> plain dicts (the
citation viewer: where a quote sits on the PDF's pages; see the section at the end).

The PDF comes from outside: refuse password-protected, oversized and image-only (scanned) files.
No OCR here: a scanned PDF raises ScannedPdfError; the extraction service then OCRs it (ocr.py, if
installed; else downloaded papers fall back to the abstract) and the result comes back through extract_pdf.
A text layer that EXISTS but is garbled is caught one step later (text_quality.py, in the service).

ISOLATION: the app calls the *_isolated() versions. They run PyMuPDF in a CHILD PROCESS (forked from a clean
forkserver, so no state is shared with the worker) with a wall-clock time limit and, on Linux, rlimits on CPU time and
address space. A malformed PDF or a "PDF bomb" that hangs or eats memory is killed cleanly and the job fails
with a clear ExtractionError; a thread (asyncio.to_thread) could not be killed. If the job itself is
cancelled (the worker's time limit), the child is killed too.
"""

import asyncio
import multiprocessing
import re
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher

import pymupdf
import pymupdf4llm

from app.domain.errors import ExtractionError, ScannedPdfError
from app.integrations.extraction.sections import Extraction, split_markdown

MIN_CHARS_PER_PAGE = 200          # less text than this on average = pictures of pages, not text
PARSE_TIMEOUT_S = 120.0           # defaults for the isolated parse (the app passes its settings)
PARSE_MEMORY_MB = 2048


def first_page_text(data: bytes, limit: int = 3000) -> str:
    """Everything printed on page 1, page header included (journal, year and title often sit there, and
    extract_pdf drops page headers). For reading an upload's title/authors/year; '' if unreadable."""
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass or doc.page_count == 0:
                return ""
            return doc[0].get_text()[:limit].strip()
    except Exception:            # noqa: BLE001 (metadata is optional: the caller falls back to the filename)
        return ""


def extract_pdf(data: bytes, max_pages: int = 100) -> Extraction:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ExtractionError(f"cannot open PDF: {type(e).__name__}") from e
    with doc:
        if doc.needs_pass:
            raise ExtractionError("PDF is password-protected")
        if doc.page_count == 0 or doc.page_count > max_pages:
            raise ExtractionError(f"unsupported page count: {doc.page_count} (max {max_pages})")
        chars = sum(len(page.get_text()) for page in doc)
        if chars < MIN_CHARS_PER_PAGE * doc.page_count:
            raise ScannedPdfError("no text layer (scanned PDF): would need OCR")
        markdown = pymupdf4llm.to_markdown(doc, use_ocr=False, header=False, footer=False,
                                           show_progress=False)
        return Extraction(split_markdown(markdown), page_count=doc.page_count)


# ---------- running the parse in a child process ----------

async def extract_pdf_isolated(data: bytes, max_pages: int = 100, *, timeout_s: float = PARSE_TIMEOUT_S,
                               memory_mb: int = PARSE_MEMORY_MB) -> Extraction:
    """extract_pdf() in a killable child process. Raises ExtractionError (ScannedPdfError...) as extract_pdf
    does, plus ExtractionError when the child runs out of time or memory or dies."""
    return await run_isolated(extract_pdf, data, max_pages, timeout_s=timeout_s, memory_mb=memory_mb)


async def first_page_text_isolated(data: bytes, limit: int = 3000, *, timeout_s: float = PARSE_TIMEOUT_S,
                                   memory_mb: int = PARSE_MEMORY_MB) -> str:
    """first_page_text() in a killable child process; '' if it fails in any way (metadata is optional)."""
    try:
        return await run_isolated(first_page_text, data, limit, timeout_s=timeout_s, memory_mb=memory_mb)
    except ExtractionError:
        return ""


async def run_isolated(fn, *args, timeout_s: float, memory_mb: int):
    """Run fn(*args) (a module-level function) in a fresh child process and return its result.
    Its exception is raised here if it is picklable (ExtractionError & co are); a timeout, the memory limit
    or a crash -> ExtractionError with a message written for the user."""
    context = _context()
    receive, send = context.Pipe(duplex=False)
    child = context.Process(target=_child_main, args=(send, fn, args, timeout_s, memory_mb), daemon=True)
    child.start()
    send.close()                                         # ours is closed: EOF if the child dies without a reply
    try:
        ready = await asyncio.to_thread(receive.poll, timeout_s)
        if not ready:
            raise ExtractionError(f"reading this PDF took longer than {timeout_s:g} s and was stopped "
                                  "(the file may be malformed)")
        try:
            status, value = await asyncio.to_thread(receive.recv)
        except EOFError:                                 # died without answering: killed by a limit, or crashed
            await asyncio.to_thread(child.join, 5)
            raise ExtractionError(_death_reason(child.exitcode, timeout_s)) from None
        if status == "ok":
            return value
        raise value
    finally:                                             # also on cancellation (the job's own time limit)
        if child.is_alive():
            child.kill()                                 # first: a thread still polling then sees EOF
        child.join(5)                                    # killed (or already done): returns at once
        receive.close()
        if not child.is_alive():
            child.close()


_CONTEXT = None


def _context():
    """Linux/macOS: a forkserver with PyMuPDF already imported (a clean server process, started once; each
    parse is a fork of it: ~ms instead of ~3 s to re-import PyMuPDF). Never a plain fork of the worker, which
    has threads and an event loop. Elsewhere: spawn."""
    global _CONTEXT
    if _CONTEXT is None:
        if "forkserver" in multiprocessing.get_all_start_methods():
            _CONTEXT = multiprocessing.get_context("forkserver")
            _CONTEXT.set_forkserver_preload([__name__])
        else:
            _CONTEXT = multiprocessing.get_context("spawn")
    return _CONTEXT


def _death_reason(exitcode: int | None, timeout_s: float) -> str:
    if exitcode is not None and exitcode < 0 and sys.platform != "win32":
        import signal
        if -exitcode == signal.SIGXCPU:
            return f"reading this PDF used more than {timeout_s:g} s of CPU and was stopped (the file may be malformed)"
        if -exitcode in (signal.SIGKILL, signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS):
            return "the PDF reader crashed or ran out of memory on this file (it may be malformed)"
    return f"the PDF reader stopped unexpectedly on this file (exit code {exitcode})"


def _child_main(send, fn, args, timeout_s: float, memory_mb: int) -> None:
    """In the child: set the limits, run fn, send ("ok", result) or ("error", exception) back."""
    _limit_resources(timeout_s, memory_mb)
    try:
        result = ("ok", fn(*args))
    except MemoryError:
        result = ("error", ExtractionError(f"this PDF needs more than {memory_mb} MB of memory to read "
                                           "(it may be malformed)"))
    except ExtractionError as e:
        result = ("error", e)
    except Exception as e:  # noqa: BLE001 (anything else: a plain ExtractionError, always picklable)
        result = ("error", ExtractionError(f"cannot read PDF: {type(e).__name__}"))
    try:
        send.send(result)
    except Exception as e:  # noqa: BLE001 (e.g. the result could not be pickled)
        send.send(("error", ExtractionError(f"cannot read PDF: {type(e).__name__}")))
    finally:
        send.close()


def _limit_resources(timeout_s: float, memory_mb: int) -> None:
    """Linux/macOS: CPU seconds (SIGXCPU just after the wall-clock limit) and address space. Elsewhere the
    wall-clock limit in the parent is the only guard."""
    try:
        import resource
    except ImportError:
        return
    cpu = int(timeout_s) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
    if memory_mb > 0:
        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


# ---------- locating a quote in the PDF (the citation viewer) ----------
#
# A citation's quote was checked against the paper's TEXT (grounding.py); here it is found again in the PDF's
# own words, so the viewer can draw boxes around it. Plain values in and out (they cross the process boundary).
#
#   1. page.search_for(quote) on each page: PyMuPDF's own search (joins "rando-\nmized" and lines; ignores case).
#   2. word level: every word of the PDF (page.get_text("words"), content order = column by column), reduced to
#      its letters and digits after NFKC (ligatures "ﬁ" -> "fi"; curly quotes, dashes, "±", Markdown marks and
#      spaces disappear); a word ending a line with "-" is joined to the next ("rando-" + "mized"). The quote,
#      reduced the same way, is found
#        exact  as one run of letters/digits across words, lines, columns and pages ("caf feine" too)
#        fuzzy  word by word from a shared 3-word anchor (as grounding does), similarity >= 0.85
#   3. a quote trimmed with "..." is placed piece by piece, each piece close after the previous one.
#   4. not placed: the passage it came from (similarity >= 0.6), method "passage"; else "none".
# Words found -> their boxes -> one rect per text line, normalised 0..1 of the displayed page, origin top-left.

LOCATOR_VERSION = "2"            # part of the cache key: bump it whenever the matching changes
LOCATE_TIMEOUT_S = 30.0
LOCATE_MEMORY_MB = 1024
LOCATE_MAX_PAGES = 300
QUOTE_FUZZY = 0.85               # grounding.QUOTE_MATCH
PASSAGE_FUZZY = 0.6              # a passage (Markdown, tables, its heading) differs more from the page's words
FUZZY_MIN_WORDS = 6              # shorter pieces: exact only (as grounding)
SEARCH_FOR_MIN_WORDS = 4         # page.search_for on shorter quotes could hit inside other words ("5 mg" in "15 mg")
JOINED_ANY_START = 20            # a match that doesn't start AND end at word boundaries needs this many letters
MAX_GAP_WORDS = 40               # ellipsis: the next piece starts within this many words of the previous one's end
MAX_PASSAGE_WORDS = 400
MAX_TRIES = 40
EDGE_BAND = 0.06                 # page furniture: a line wholly in the top/bottom 6% (running head, footer) ...
NUMBER_BAND = 0.1                # ... a bare number in the top/bottom 10% (page number) ...
SIDE_MARGIN = 0.12               # ... or a bare number in the outer 12% (line numbers of a preprint)
_ELLIPSIS = re.compile(r"\[\s*(?:\.\s*){3}\]|\[\s*…\s*\]|(?:\.\s*){3}|…")    # as grounding.ELLIPSIS
_MARKS = re.compile(r"[*_`#|]")                                               # Markdown left in a chunk's text
_LINE_END_HYPHENS = ("-", "­", "‐")                                 # hyphen, soft hyphen, Unicode hyphen


def text_key(text: str) -> str:
    """What texts are compared on: NFKC, lower case, letters and digits only ("ﬁ" -> "fi", no spaces)."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).lower() if ch.isalnum())


def locate_quote(data: bytes, quote: str, passage: str = "", max_pages: int = LOCATE_MAX_PAGES) -> dict:
    """{"page_count", "method", "matches": [{"page" (1-based), "rects": [[x0, y0, x1, y1] 0..1], "score"}]}:
    the pages of the ONE best placement, in reading order. Raises ExtractionError if the PDF can't be read."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ExtractionError(f"cannot open PDF: {type(e).__name__}") from e
    with doc:
        if doc.needs_pass:
            raise ExtractionError("PDF is password-protected")
        pages = [doc[i] for i in range(min(doc.page_count, max_pages))]
        result = {"page_count": doc.page_count, "method": "none", "matches": []}
        pieces = [p for p in (" ".join(_MARKS.sub(" ", x).split()) for x in _ELLIPSIS.split(quote or ""))
                  if text_key(p)]
        if len(pieces) == 1 and len(pieces[0].split()) >= SEARCH_FOR_MIN_WORDS:
            if found := _search_for(pages, unicodedata.normalize("NFKC", pieces[0])):
                return {**result, "method": "exact", "matches": found}
        raw = [page.get_text("words") for page in pages]
        words = _Words(pages, raw)
        placed = words.place(pieces, QUOTE_FUZZY) if pieces else None
        if pieces and (placed is None or placed[1] < 1.0):
            # not exact: running heads, footers, page and line numbers, a sideways "Downloaded from ..." between
            # the quote's words (typically over a page break) break the match. Try again without them.
            clean = _Words(pages, raw, skip_furniture=True)
            if (better := clean.place(pieces, QUOTE_FUZZY)) is not None and (placed is None or better[1] > placed[1]):
                words, placed = clean, better
        if placed is not None:
            spans, score = placed
            return {**result, "method": "exact" if score >= 1.0 else "fuzzy", "matches": words.matches(spans, score)}
        passage = " ".join(_MARKS.sub(" ", passage or "").split()[:MAX_PASSAGE_WORDS])
        if text_key(passage) and (found := words.candidates(passage, PASSAGE_FUZZY)):
            begin, end, score = found[0]
            return {**result, "method": "passage", "matches": words.matches([(begin, end)], score)}
        return result


def _search_for(pages: list, needle: str) -> list[dict]:
    """PyMuPDF's search, page by page: the first page that has the quote (one entry: its line rects)."""
    for number, page in enumerate(pages, start=1):
        try:
            rects = page.search_for(needle)
        except Exception:        # noqa: BLE001 (a page the search can't read: the word level may still place it)
            continue
        if rects:
            return [{"page": number, "rects": [_normal(page, r) for r in rects], "score": 1.0}]
    return []


def _normal(page, rect) -> list[float]:
    """A rect in PyMuPDF's unrotated page space -> [x0, y0, x1, y1] as fractions of the DISPLAYED page."""
    r = pymupdf.Rect(rect)
    if page.rotation:
        r = r * page.rotation_matrix
    r.normalize()
    width, height = page.rect.width or 1.0, page.rect.height or 1.0

    def clip(value: float) -> float:
        return round(min(max(value, 0.0), 1.0), 4)
    return [clip(r.x0 / width), clip(r.y0 / height), clip(r.x1 / width), clip(r.y1 / height)]


class _Words:
    """Every word of the PDF in content order, as a key (letters/digits) and its boxes."""

    def __init__(self, pages: list, raw_words: list[list] | None = None, skip_furniture: bool = False):
        self.pages = pages
        self.keys: list[str] = []                 # one per word ("rando-" + "mized" at a line end: one word)
        self.boxes: list[list[tuple]] = []        # per word: [(page index, block, line, (x0, y0, x1, y1))]
        join_next = False
        for index, page in enumerate(pages):
            raw = raw_words[index] if raw_words is not None else page.get_text("words")
            if skip_furniture:
                furniture = _furniture_lines(page, raw)
                raw = [w for w in raw if (w[5], w[6]) not in furniture]
            for i, (x0, y0, x1, y1, text, block, line, _) in enumerate(raw):
                key = text_key(text)
                box = (index, block, line, (x0, y0, x1, y1))
                if join_next and self.keys:
                    self.keys[-1] += key
                    self.boxes[-1].append(box)
                elif key:
                    self.keys.append(key)
                    self.boxes.append([box])
                else:                             # punctuation only ("±", "–"): no key, covered by its line's rect
                    join_next = False
                    continue
                last_on_line = i + 1 == len(raw) or tuple(raw[i + 1][5:7]) != (block, line)
                join_next = last_on_line and bool(key) and text.endswith(_LINE_END_HYPHENS)
        self.offsets: list[int] = []              # where each word starts in the joined text
        at = 0
        for key in self.keys:
            self.offsets.append(at)
            at += len(key)
        self.joined = "".join(self.keys)
        self._anchors: dict[tuple[str, str, str], list[int]] | None = None

    def place(self, pieces: list[str], threshold: float) -> tuple[list[tuple[int, int]], float] | None:
        """The word spans of all pieces, in order, each starting within MAX_GAP_WORDS of the previous one's end,
        and the lowest piece score; None if a piece can't be placed."""
        for first in self.candidates(pieces[0], threshold)[:MAX_TRIES]:
            spans, score, at = [first[:2]], first[2], first[1]
            for piece in pieces[1:]:
                found = self.candidates(piece, threshold, at, at + MAX_GAP_WORDS)
                if not found:
                    break
                spans.append(found[0][:2])
                score, at = min(score, found[0][2]), found[0][1]
            else:
                return spans, score
        return None

    def candidates(self, text: str, threshold: float, start: int = 0,
                   max_start: int | None = None) -> list[tuple[int, int, float]]:
        """(first word, word after the last, score) for the text, from word `start` on: every exact match in
        order, else the best fuzzy one if it reaches the threshold."""
        found = self._exact(text_key(text), start, max_start)
        if found:
            return found
        words = [k for k in (text_key(w) for w in text.split()) if k]
        if len(words) < FUZZY_MIN_WORDS:
            return []
        best = self._fuzzy(words, start, max_start)
        return [best] if best is not None and best[2] >= threshold else []

    def _exact(self, needle: str, start: int, max_start: int | None) -> list[tuple[int, int, float]]:
        if not needle or start >= len(self.offsets):
            return []
        aligned, loose = [], []
        pos = self.joined.find(needle, self.offsets[start])
        while pos >= 0 and len(aligned) + len(loose) < MAX_TRIES:
            begin = bisect_right(self.offsets, pos) - 1
            if max_start is not None and begin > max_start:
                break
            end = bisect_left(self.offsets, pos + len(needle))
            if self.offsets[begin] == pos and (end == len(self.offsets) or self.offsets[end] == pos + len(needle)):
                aligned.append((begin, end, 1.0))
            elif len(needle) >= JOINED_ANY_START:   # "5 mg" must not match inside "15 mg"; a long phrase may
                loose.append((begin, end, 1.0))
            pos = self.joined.find(needle, pos + 1)
        return aligned or loose

    def _fuzzy(self, words: list[str], start: int, max_start: int | None) -> tuple[int, int, float] | None:
        """Grounding's idea: a shared 3-word run says where the text may begin; then compare word by word."""
        anchors = self._anchor_index()
        tried: set[int] = set()
        best: tuple[int, int, float] | None = None
        for j in range(len(words) - 2):
            for i in anchors.get((words[j], words[j + 1], words[j + 2]), [])[:20]:
                lo = max(start, i - j)
                if lo in tried or i < start or (max_start is not None and lo > max_start):
                    continue
                tried.add(lo)
                matcher = SequenceMatcher(None, words, self.keys[lo: lo + len(words) + 2], autojunk=False)
                blocks = [b for b in matcher.get_matching_blocks() if b.size]
                begin, end = lo + blocks[0].b, lo + blocks[-1].b + blocks[-1].size
                # scored on the words it covers (the window's 2 spare words would lower every score)
                ratio = round(SequenceMatcher(None, words, self.keys[begin:end], autojunk=False).ratio(), 3)
                if best is None or ratio > best[2]:
                    best = (begin, end, ratio)
                if len(tried) >= MAX_TRIES * 5:
                    return best
        return best

    def _anchor_index(self) -> dict[tuple[str, str, str], list[int]]:
        if self._anchors is None:
            self._anchors = {}
            for i in range(len(self.keys) - 2):
                self._anchors.setdefault((self.keys[i], self.keys[i + 1], self.keys[i + 2]), []).append(i)
        return self._anchors

    def matches(self, spans: list[tuple[int, int]], score: float) -> list[dict]:
        """Word spans -> one entry per page (in order) with one rect per text line (the union of its words)."""
        lines: dict[tuple[int, int, int], list[float]] = {}
        for begin, end in spans:
            for boxes in self.boxes[begin:end]:
                for page, block, line, (x0, y0, x1, y1) in boxes:
                    r = lines.get((page, block, line))
                    lines[(page, block, line)] = ([min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1)]
                                                  if r else [x0, y0, x1, y1])
        pages: dict[int, list[list[float]]] = {}
        for (page, _, _), rect in lines.items():
            pages.setdefault(page, []).append(_normal(self.pages[page], rect))
        return [{"page": page + 1, "rects": rects, "score": score} for page, rects in sorted(pages.items())]


def _furniture_lines(page, raw: list) -> set[tuple[int, int]]:
    """(block, line) of the page's furniture: a sideways line on an upright page ("Downloaded from ..."), a line
    wholly in the top/bottom EDGE_BAND (running head, footer), and a bare number in the top/bottom NUMBER_BAND
    (page number) or the outer SIDE_MARGIN (line numbers). In PyMuPDF's unrotated page space."""
    width, height = page.cropbox.width or 1.0, page.cropbox.height or 1.0
    lines: dict[tuple[int, int], list] = {}
    for x0, y0, x1, y1, text, block, line, _ in raw:
        entry = lines.setdefault((block, line), [x0, y0, x1, y1, "", 0])
        entry[:4] = [min(entry[0], x0), min(entry[1], y0), max(entry[2], x1), max(entry[3], y1)]
        entry[4] += text_key(text)
        entry[5] += 1
    sideways = {k for k, (x0, y0, x1, y1, _, _) in lines.items() if (y1 - y0) > 3 * max(x1 - x0, 1e-6) and y1 - y0 > 20}
    upright = sum(n for k, (*_, n) in lines.items() if k not in sideways) > sum(lines[k][5] for k in sideways)
    found = set(sideways) if upright else set()
    for k, (x0, y0, x1, y1, key, _) in lines.items():
        top, bottom, left, right = y0 / height, y1 / height, x0 / width, x1 / width
        number = key.isdigit() and len(key) <= 4
        if (bottom < EDGE_BAND or top > 1 - EDGE_BAND
                or (number and (bottom < NUMBER_BAND or top > 1 - NUMBER_BAND
                                or right < SIDE_MARGIN or left > 1 - SIDE_MARGIN))):
            found.add(k)
    return found


async def locate_quote_isolated(data: bytes, quote: str, passage: str = "", *,
                                timeout_s: float = LOCATE_TIMEOUT_S, memory_mb: int = LOCATE_MEMORY_MB) -> dict:
    """locate_quote() in a killable child process (the PDF comes from outside). Raises ExtractionError."""
    return await run_isolated(locate_quote, data, quote, passage, timeout_s=timeout_s, memory_mb=memory_mb)
