"""The OCRmyPDF adapter (upload step 3b) with tiny fake 'ocrmypdf' programs: success, crash, hang.
Real subprocesses, so the pipes, exit codes and the time limit are really tested; OCRmyPDF itself is not needed."""

import os
import stat

import pytest

from app.domain.errors import ExtractionError
from app.integrations.extraction import ocr as ocr_module
from app.integrations.extraction.ocr import OcrMyPdf, find_ocr


def program(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


async def test_ocr_returns_what_the_program_writes(tmp_path):
    # the fake 'OCR': checks it got the expected flags, then echoes the PDF back with a marker
    fake = program(tmp_path, "ok", 'case "$*" in *--skip-text*"- -"*) ;; *) exit 9 ;; esac\n'
                                   'cat; printf " +text layer"')
    assert await OcrMyPdf(fake).ocr(b"%PDF-1.7 scan") == b"%PDF-1.7 scan +text layer"


async def test_ocr_failure_becomes_a_readable_error(tmp_path):
    fake = program(tmp_path, "crash", 'cat > /dev/null; echo "starting" >&2; echo "InputFileError: not a PDF" >&2; exit 2')
    with pytest.raises(ExtractionError, match="OCR failed: InputFileError: not a PDF"):
        await OcrMyPdf(fake).ocr(b"%PDF-1.7 scan")


async def test_ocr_that_hangs_is_stopped(tmp_path):
    fake = program(tmp_path, "hang", "sleep 30")
    with pytest.raises(ExtractionError, match="longer than"):
        await OcrMyPdf(fake, timeout_s=0.5).ocr(b"%PDF-1.7 scan")


def test_find_ocr_is_none_when_not_installed(monkeypatch):
    monkeypatch.setattr(ocr_module.shutil, "which", lambda name: None)
    assert find_ocr() is None
    monkeypatch.setattr(ocr_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    found = find_ocr(timeout_s=60, language="eng+deu")
    assert found.binary == "/usr/bin/ocrmypdf" and found.language == "eng+deu"


@pytest.fixture(autouse=True)
def posix_only():
    if os.name != "posix":
        pytest.skip("fake programs are shell scripts (run the tests in WSL)")


async def test_stopping_ocr_also_stops_the_programs_it_started(tmp_path):
    """OCRmyPDF runs Tesseract as child processes: a timeout must not leave them running."""
    marker = tmp_path / "child.pid"
    fake = program(tmp_path, "parent", f"sleep 30 & echo $! > {marker}; wait")
    with pytest.raises(ExtractionError, match="longer than"):
        await OcrMyPdf(fake, timeout_s=0.5).ocr(b"%PDF-1.7 scan")
    child = int(marker.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)                        # signal 0 = "does it exist?": it must be gone
