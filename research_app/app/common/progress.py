"""
Progress messages from long runs ("screening papers 1-20 ...").

Async (step 7.1): a background job saves every message to the database, which must be awaited.
The CLI passes `printer()`; code that doesn't care passes nothing and gets `quiet`.
"""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from app.common.logging import get_logger

log = get_logger(__name__)

Progress = Callable[[str], Awaitable[None]]


async def quiet(_message: str) -> None:
    """The default: progress goes nowhere."""


def printer(prefix: str = "  · ") -> Progress:
    """Progress for the command line: print each message."""
    async def say(message: str) -> None:
        print(f"{prefix}{message}")
    return say


# ---------- announcing long waits (1 Dec 2026) ----------
# The job timeline showed a run sleeping 2.5 minutes on the embedding quota while its progress still said
# "comparing papers...": it looked stuck. Code deep inside the gateway or the embedder has no `say`, so a job
# puts its own in a ContextVar (like run_context.py) and announce() writes to it. Outside a job: nowhere.

ANNOUNCE_AFTER_S = 5.0          # shorter waits are not worth a progress line

_CURRENT: ContextVar[Progress | None] = ContextVar("progress", default=None)


@contextmanager
def progress_scope(say: Progress) -> Iterator[None]:
    token = _CURRENT.set(say)
    try:
        yield
    finally:
        _CURRENT.reset(token)


async def announce(message: str) -> None:
    """A progress line for the job we are in (if any). Never fails the caller."""
    say = _CURRENT.get()
    if say is None:
        return
    try:
        await say(message)
    except Exception:                    # noqa: BLE001 (a progress line must never break the work)
        log.warning("could not save a progress line: %s", message)
