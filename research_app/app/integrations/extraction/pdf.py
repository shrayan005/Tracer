"""
PDF extraction with PyMuPDF + pymupdf4llm: fixes the reading order of two-column pages, marks
headings with '#', turns tables into Markdown tables. Then the Markdown is cut into sections.

LICENSE: PyMuPDF is AGPL-3.0 (or a paid Artifex licence). It is used ONLY in this file, so before
the app is opened to other users it can be replaced (e.g. by GROBID, Apache-2.0) without touching
anything else. Everything else only sees extract_pdf() -> Extraction.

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
import sys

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
