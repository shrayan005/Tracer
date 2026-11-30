"""
OCR for scanned PDFs (upload step 3b): OCRmyPDF, run as a separate program.

A scanned PDF holds only PICTURES of its pages. OCRmyPDF recognises the letters in those pictures (with
Tesseract) and returns the same PDF with an invisible text layer behind each page, so the normal PDF
extractor (pdf.py) can then read it like any other PDF.

    free + private  runs on this machine: uploads never leave it
    slow            about 1-3 s per page on a CPU, so ONLY used when a PDF has no text, or text so garbled
                    (an old publisher's OCR) it can't be quoted (text_quality.py); never for normal PDFs
    safe            a separate process with a time limit: a huge or broken scan is killed, the worker lives on

Install it in WSL once:   sudo apt install -y ocrmypdf        (brings Tesseract + English)
Not installed? find_ocr() returns None and scanned uploads fail with a clear message instead.
"""

import asyncio
import os
import shutil
import signal
from typing import Protocol

from app.common.logging import get_logger
from app.domain.errors import ExtractionError

log = get_logger(__name__)


class Ocr(Protocol):
    async def ocr(self, data: bytes, *, replace_text: bool = False) -> bytes: ...


class OcrMyPdf:
    def __init__(self, binary: str, *, timeout_s: float = 600, language: str = "eng", jobs: int = 2):
        self.binary = binary
        self.timeout_s = timeout_s
        self.language = language         # Tesseract language(s), e.g. "eng" or "eng+deu" (needs the language pack)
        self.jobs = jobs                 # pages recognised at the same time (CPU cores)

    async def ocr(self, data: bytes, *, replace_text: bool = False) -> bytes:
        """The PDF with a text layer added. '-' '-' = read the PDF from stdin, write the result to stdout.
        replace_text=True: the PDF HAS a text layer but it is garbled (old OCR): every page is recognised
        again and the old layer is thrown away (--force-ocr). Otherwise pages with text are kept (--skip-text)."""
        process = await asyncio.create_subprocess_exec(
            self.binary, "--force-ocr" if replace_text else "--skip-text",
            "--output-type", "pdf", "--optimize", "0",   # no PDF/A conversion, no image optimising: faster
            "-l", self.language, "--jobs", str(self.jobs), "--quiet", "-", "-",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)                  # its own process group: see stop() below
        try:
            out, err = await asyncio.wait_for(process.communicate(data), self.timeout_s)
        except TimeoutError:
            await stop(process)
            raise ExtractionError(f"OCR took longer than {self.timeout_s:.0f} s and was stopped") from None
        except BaseException:                        # the job itself was cancelled: stop OCR too, pass it on
            await stop(process)
            raise
        if process.returncode != 0 or not out:
            reason = (err.decode(errors="replace").strip().splitlines() or ["no output"])[-1][:200]
            log.warning("ocrmypdf failed (exit %s): %s", process.returncode, reason)
            raise ExtractionError(f"OCR failed: {reason}")
        return out


async def stop(process: asyncio.subprocess.Process) -> None:
    """Kill OCRmyPDF AND the programs it started (Tesseract per page): killing only the parent would leave
    them running in the background, using the CPU. They share one process group, so it is killed whole."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:                       # already gone
        pass
    await process.wait()


def find_ocr(*, timeout_s: float = 600, language: str = "eng") -> OcrMyPdf | None:
    """OCRmyPDF if it is installed on this machine, else None."""
    binary = shutil.which("ocrmypdf")
    if binary is None:
        log.info("ocrmypdf is not installed: scanned PDFs can't be read (sudo apt install -y ocrmypdf)")
        return None
    return OcrMyPdf(binary, timeout_s=timeout_s, language=language)
