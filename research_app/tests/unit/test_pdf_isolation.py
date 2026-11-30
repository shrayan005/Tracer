"""PDF parsing runs in a child process (pdf.py run_isolated): a hang or a memory blow-up is killed cleanly and
the job gets a clear ExtractionError; the worker itself carries on."""

import asyncio
import os
import sys
import time
from pathlib import Path

import pymupdf
import pytest

from app.domain.errors import ExtractionError, ScannedPdfError
from app.integrations.extraction.pdf import extract_pdf_isolated, first_page_text_isolated, run_isolated
from tests.unit.test_extraction import BODY, make_pdf

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="rlimits / pid checks: Linux")


# ---------- run in the CHILD (module level: the spawned child imports them) ----------

def hang(pid_file: str) -> None:
    Path(pid_file).write_text(str(os.getpid()))
    while True:                               # a parser stuck in a loop on a malformed PDF
        time.sleep(0.05)


def eat_memory(megabytes: int) -> int:
    return len(bytearray(megabytes * 1024 * 1024))     # a "PDF bomb" expanding in memory


def crash() -> None:
    os._exit(3)                               # a parser that takes the process down


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def wait_for_pid(pid_file: Path) -> int:
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text():
            return int(pid_file.read_text())
        await asyncio.sleep(0.05)
    raise AssertionError("the child never started")


# ---------- the tests ----------

async def test_a_text_pdf_is_read_in_the_child():
    data = make_pdf([[("Triceps Function", 20), ("Introduction", 16), (BODY, 10)],
                     [("Methods", 16), (BODY, 10), ("Results", 16), (BODY, 10)]])
    result = await extract_pdf_isolated(data)
    assert result.page_count == 2 and "methods" in [s.kind for s in result.sections]
    assert "Triceps" in await first_page_text_isolated(data)


async def test_the_childs_own_errors_come_back_as_they_are():
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(50, 50, 500, 700), fill=(0.9, 0.9, 0.9))
    with pytest.raises(ScannedPdfError, match="scanned PDF"):           # the OCR path still sees its error type
        await extract_pdf_isolated(doc.tobytes())
    with pytest.raises(ExtractionError, match="cannot open PDF"):
        await extract_pdf_isolated(b"%PDF-1.7 this is not really a pdf")
    assert await first_page_text_isolated(b"not a pdf") == ""


@linux_only
async def test_a_parse_that_runs_too_long_is_killed(tmp_path):
    pid_file = tmp_path / "pid"
    started = time.monotonic()
    with pytest.raises(ExtractionError, match="took longer than 5 s"):
        await run_isolated(hang, str(pid_file), timeout_s=5, memory_mb=0)
    assert time.monotonic() - started < 15
    assert not is_alive(int(pid_file.read_text()))                     # killed, and reaped: no zombie


@linux_only
async def test_a_cancelled_job_kills_its_parse(tmp_path):
    pid_file = tmp_path / "pid"
    task = asyncio.create_task(run_isolated(hang, str(pid_file), timeout_s=60, memory_mb=0))
    pid = await wait_for_pid(pid_file)
    task.cancel()                                                        # the worker's job time limit
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not is_alive(pid)


@linux_only
async def test_a_parse_over_the_memory_limit_fails_cleanly():
    with pytest.raises(ExtractionError, match="more than 512 MB"):
        await run_isolated(eat_memory, 2048, timeout_s=30, memory_mb=512)
    assert await run_isolated(eat_memory, 10, timeout_s=30, memory_mb=512) == 10 * 1024 * 1024   # under it: fine


async def test_a_crashed_parser_is_a_clear_error():
    with pytest.raises(ExtractionError, match="stopped unexpectedly"):
        await run_isolated(crash, timeout_s=30, memory_mb=0)
