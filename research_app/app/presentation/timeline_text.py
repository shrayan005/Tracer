"""
A job's timeline as text for the terminal (`python -m app.cli jobs timeline 42`): the summary, then a
waterfall where every row is one span drawn at its real start and length.

    0:00.0 |██████████                              |  31.7s  discovery
    0:00.4 | ███                                    |   9.8s    search round 1
    0:31.7 |          ░░░                           |   4.0s    wait: retry backoff
"""

from app.domain.schemas import JobTimeline, TimelineSpan

BAR = 48                                   # characters for the whole job
FILL = {"wait": "░", "queue": "·"}         # time doing nothing looks different from work
MARK = {"wait": "~", "queue": "."}


def seconds(ms: int) -> str:
    return f"{ms / 1000:.1f}s" if ms < 60_000 else f"{ms // 60_000} min {ms % 60_000 / 1000:.0f}s"


def clock(ms: int) -> str:
    return f"{ms // 60_000}:{ms % 60_000 / 1000:04.1f}"


def depths(spans: list[TimelineSpan]) -> dict[str, int]:
    """How deep each span sits in the tree (the job = 0). Spans come parent-first (sorted by start)."""
    depth: dict[str, int] = {}
    for s in spans:
        depth[s.span_id] = 0 if s.parent_id is None else depth.get(s.parent_id, 0) + 1
    return depth


def render(timeline: JobTimeline, *, min_ms: int = 300, max_depth: int = 4, max_rows: int = 150) -> str:
    summary = timeline.summary
    if summary is None:
        still = timeline.status in ("queued", "running")
        return (f"job {timeline.job_id}: no timeline " +
                ("yet (it is saved when the job ends)" if still else "(tracing was off, or the job is older)"))
    total = max(summary.total_ms, 1)
    out = [f"job {timeline.job_id} · {timeline.kind} · {timeline.status} · {seconds(summary.total_ms)}",
           f"  {summary.llm_calls} LLM calls ({summary.llm_attempts} attempts, {summary.failed_attempts} failed)",
           "", "where the time went (things running at the same time are counted once)"]
    for label, ms in (("LLM providers", summary.llm_ms), ("searches / downloads", summary.http_ms),
                      ("embeddings", summary.embed_ms), ("waiting: rate limits", summary.wait_ms),
                      ("waiting: own limits", summary.queue_ms), ("other (code, database)", summary.other_ms)):
        if ms:
            out.append(f"  {label:<24} {_bar(ms, total, 20)} {seconds(ms):>9} {ms * 100 // total:>3}%")

    if summary.stages:
        out += ["", "stages"]
        out += [f"  {s.label:<24} {seconds(s.ms):>9}" for s in summary.stages]
    if summary.waits:
        out += ["", "waits (why we slept)"]
        out += [f"  {w.label:<40} x{w.count:<3} {seconds(w.ms):>9}" for w in summary.waits]
    if summary.slowest:
        out += ["", "slowest single pieces of work"]
        out += [f"  {seconds(s.duration_ms):>9}  {s.name}{_detail(s)}" for s in summary.slowest]

    depth = depths(timeline.spans)
    rows = [s for s in timeline.spans
            if s.parent_id is not None and depth[s.span_id] <= max_depth
            and (s.duration_ms >= min_ms or s.status == "error")]
    out += ["", f"timeline (spans of {min_ms} ms or more, {max_depth} levels deep; "
                f"░ = waiting on a rate limit, · = waiting for a free slot, ✗ = failed)"]
    for s in rows[:max_rows]:
        start = s.start_ms * BAR // total
        width = max(1, s.duration_ms * BAR // total)
        bar = " " * start + FILL.get(s.kind, "█") * width
        name = ("  " * (depth[s.span_id] - 1)) + s.name + (" ✗" if s.status == "error" else "")
        out.append(f"  {clock(s.start_ms)} |{bar[:BAR]:<{BAR}}| {seconds(s.duration_ms):>8}  {name}{_detail(s)}")
    if len(rows) > max_rows:
        out.append(f"  ... {len(rows) - max_rows} more (use --min-ms or --depth to see fewer)")
    return "\n".join(out)


def _bar(ms: int, total: int, width: int) -> str:
    filled = round(ms * width / total)
    return "█" * filled + " " * (width - filled)


def _detail(s: TimelineSpan) -> str:
    a = s.attrs
    bits = []
    if "input_tokens" in a:
        bits.append(f"{a['input_tokens']:,}+{a.get('output_tokens', 0):,} tokens")
    if "papers" in a and s.kind != "stage":
        bits.append(f"{a['papers']} papers")
    if s.status == "error" and a.get("error"):
        bits.append(str(a["error"])[:70])
    return f"  ({'; '.join(bits)})" if bits else ""
