"""
Where did a job's time go? Pure functions over its saved spans (see app/common/tracing.py).

The one idea worth knowing here: spans OVERLAP. Six searches running at once for 3 s each are 3 s of the job,
not 18 s. So "time spent on X" is the UNION of X's intervals (merge overlapping [start, end) pieces, then add
up the lengths), and every *_ms in the summary is at most the job's total.
"""

from collections import defaultdict

from app.domain.schemas import TimelineSpan, TimelineSummary, TimeShare

WORK_KINDS = ("attempt", "http", "embed", "wait", "queue")   # "attempt", not "llm": an llm span also holds its waits


def union_ms(intervals: list[tuple[int, int]]) -> int:
    """Total length covered by [start, end) intervals, counting overlaps once."""
    total, current_start, current_end = 0, None, None
    for start, end in sorted(intervals):
        if current_end is None or start > current_end:          # a gap: close the previous piece
            if current_end is not None:
                total += current_end - current_start
            current_start, current_end = start, end
        else:                                                   # overlaps: extend the current piece
            current_end = max(current_end, end)
    if current_end is not None:
        total += current_end - current_start
    return total


def _intervals(spans: list[TimelineSpan], kind: str) -> list[tuple[int, int]]:
    return [(s.start_ms, s.start_ms + s.duration_ms) for s in spans if s.kind == kind]


def summarize(spans: list[TimelineSpan], slowest: int = 6) -> TimelineSummary | None:
    if not spans:
        return None
    root = next((s for s in spans if s.parent_id is None), spans[0])
    total = root.start_ms + root.duration_ms - min(s.start_ms for s in spans)
    unions = {kind: union_ms(_intervals(spans, kind)) for kind in WORK_KINDS}
    anything = union_ms([iv for kind in WORK_KINDS for iv in _intervals(spans, kind)])

    stages = [TimeShare(label=s.name, ms=s.duration_ms) for s in spans
              if s.parent_id == root.span_id and s.kind == "stage"]

    waits: dict[str, list[int]] = defaultdict(list)
    for s in spans:
        if s.kind == "wait":
            waits[s.name.removeprefix("wait: ")].append(s.duration_ms)
    wait_shares = sorted((TimeShare(label=label, ms=sum(ms), count=len(ms)) for label, ms in waits.items()),
                         key=lambda w: -w.ms)

    attempts = [s for s in spans if s.kind == "attempt"]
    work = [s for s in spans if s.kind in ("attempt", "http", "embed")]
    return TimelineSummary(
        total_ms=total, llm_ms=unions["attempt"], http_ms=unions["http"], embed_ms=unions["embed"],
        wait_ms=unions["wait"], queue_ms=unions["queue"], other_ms=max(0, total - anything),
        llm_calls=sum(1 for s in spans if s.kind == "llm"), llm_attempts=len(attempts),
        failed_attempts=sum(1 for s in attempts if s.status == "error"),
        stages=stages, waits=wait_shares,
        slowest=sorted(work, key=lambda s: -s.duration_ms)[:slowest],
    )
