"""
Tracing (1 Dec 2026): a timeline of every background job, made with OpenTelemetry.

Words:
    trace   one job from start to end (one research run, one upload, ...)
    span    one timed piece of work inside it, with a parent: the trace is a TREE of spans
                job research
                ├── discovery                       kind=stage
                │   ├── search openalex             kind=http
                │   └── llm plan                    kind=llm
                │       ├── groq #1                 kind=attempt   (429)
                │       ├── wait: retry backoff     kind=wait      (4.0 s doing nothing)
                │       └── groq #2                 kind=attempt
                └── screening                       kind=stage
                    ├── queue: screening slot       kind=queue     (waiting for OUR OWN concurrency limit)
                    └── llm screen ...

Kinds (attribute "tracer.kind") say what the time was spent ON:
    stage    a step of the pipeline (discovery, screening, ...)       -> where the time goes
    llm      one LLM request (all its attempts)                       -> work we pay for
    attempt  one try against one provider
    http     a search / lookup / download from an outside site
    embed    one batch of texts sent to the embedding model
    wait     sleeping because a provider asked us to (Retry-After, backoff, free-tier pacing)
    queue    waiting for a free slot of our own concurrency limit (a Semaphore)
"wait" and "queue" are the interesting ones: time spent doing NOTHING, which a faster design can win back.

How a span finds its parent: OpenTelemetry keeps "the current span" in a ContextVar (like run_context.py),
so code deep inside the gateway just opens a span and it nests under whatever stage is running, even
inside asyncio.gather tasks (a task copies the context it was created in).

Where spans go: every span ends up in `SpanCollector.on_end`. The collector keeps only spans of traces it was
asked to WATCH (trace_job() does that for a job); spans from a web request or the CLI are dropped, so nothing
piles up in memory. After the job, JobService saves the spans to the job_spans table (the web timeline and
`cli jobs timeline` read them). Optional: set OTEL_EXPORTER_OTLP_ENDPOINT and install
opentelemetry-exporter-otlp to ALSO send every span to a standard viewer (Jaeger, Grafana Tempo, ...).

Code that never calls setup_tracing() (tests, scripts) gets OpenTelemetry's no-op tracer: spans cost nothing.
"""

import os
import threading
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.trace import Span, Status, StatusCode

from app.common.logging import get_logger
from app.common.progress import ANNOUNCE_AFTER_S, announce

log = get_logger(__name__)

KIND = "tracer.kind"
KINDS = ("stage", "llm", "attempt", "http", "embed", "wait", "queue")
SHOW_QUEUE_AFTER_MS = 10        # a slot that was free at once (or almost) is not worth a span
MAX_SPANS_PER_TRACE = 5000      # a runaway loop must not fill the worker's memory


class SpanCollector(SpanProcessor):
    """An OpenTelemetry SpanProcessor: keeps the finished spans of WATCHED traces until someone takes them."""

    def __init__(self, max_spans: int = MAX_SPANS_PER_TRACE):
        super().__init__()
        self.max_spans = max_spans
        self._spans: dict[int, list] = defaultdict(list)
        self._watched: set[int] = set()
        self.dropped: dict[int, int] = defaultdict(int)
        self._lock = threading.Lock()       # on_end can be called from any thread

    def watch(self, trace_id: int) -> None:
        with self._lock:
            self._watched.add(trace_id)

    def take(self, trace_id: int) -> list:
        """All finished spans of this trace (and stop watching it)."""
        with self._lock:
            self._watched.discard(trace_id)
            dropped = self.dropped.pop(trace_id, 0)
            spans = self._spans.pop(trace_id, [])
        if dropped:
            log.warning("trace %032x: %d spans dropped (more than %d)", trace_id, dropped, self.max_spans)
        return spans

    # ---- the SpanProcessor interface ----
    def on_start(self, span, parent_context=None) -> None:
        pass

    def on_end(self, span) -> None:
        trace_id = span.context.trace_id
        with self._lock:
            if trace_id not in self._watched:
                return
            kept = self._spans[trace_id]
            if len(kept) < self.max_spans:
                kept.append(span)
            else:
                self.dropped[trace_id] += 1

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


_collector: SpanCollector | None = None
_tracer: trace.Tracer = trace.NoOpTracer()


def setup_tracing(enabled: bool = True) -> SpanCollector | None:
    """Turn tracing on for this process (the worker does this at startup). Safe to call twice."""
    global _collector, _tracer
    if not enabled or _collector is not None:
        return _collector
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    # our OWN provider (not the global one), so a library that sets the global provider can't take our spans
    provider = TracerProvider(resource=Resource.create({"service.name": "tracer-worker"}))
    collector = SpanCollector()
    provider.add_span_processor(collector)
    _add_otlp_export(provider)
    _collector, _tracer = collector, provider.get_tracer("tracer")
    return collector


def _add_otlp_export(provider) -> None:
    """Also send spans to a standard OpenTelemetry viewer, if one is configured (optional)."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but opentelemetry-exporter-otlp is not installed")
        return
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    log.info("tracing: also exporting spans to %s", os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"])


def reset_tracing() -> None:
    """Back to the no-op tracer (tests)."""
    global _collector, _tracer
    _collector, _tracer = None, trace.NoOpTracer()


def _attributes(kind: str, attrs: dict) -> dict:
    """OpenTelemetry attributes must be str/bool/int/float (or lists of them): drop None, str() the rest."""
    out: dict = {KIND: kind}
    for key, value in attrs.items():
        if value is None:
            continue
        out[key] = value if isinstance(value, (str, bool, int, float)) else str(value)
    return out


@contextmanager
def span(name: str, kind: str = "stage", **attrs) -> Iterator[Span]:
    """Time the block as one span (nested under the current one). An exception marks it as an error."""
    with _tracer.start_as_current_span(name, attributes=_attributes(kind, attrs)) as current:
        yield current


def annotate(**attrs) -> None:
    """Add details to the CURRENT span (e.g. how many papers a search returned)."""
    current = trace.get_current_span()
    if current.is_recording():
        for key, value in _attributes("", attrs).items():
            if key != KIND:
                current.set_attribute(key, value)


def mark_error(message: str) -> None:
    """The current span failed (without an exception: e.g. a provider error that will be retried)."""
    current = trace.get_current_span()
    if current.is_recording():
        current.set_status(Status(StatusCode.ERROR, message[:300]))


async def wait(sleep: Callable[[float], Awaitable[None]], seconds: float, reason: str, **attrs) -> None:
    """await sleep(seconds), recorded as a 'wait' span: time spent doing nothing because something asked us to.
    A long wait is also announced in the job's progress (else the run just looks stuck)."""
    if seconds >= ANNOUNCE_AFTER_S:
        await announce(f"waiting {seconds:.0f}s: {reason}")
    with span(f"wait: {reason}", kind="wait", seconds=round(seconds, 2), **attrs):
        await sleep(seconds)


def record_past(name: str, kind: str, started_ns: int, ended_ns: int | None = None, **attrs) -> None:
    """A span for something that ALREADY happened (start time measured before we knew it was worth a span),
    e.g. a queue wait that turned out to be long."""
    if not isinstance(_tracer, trace.NoOpTracer):
        past = _tracer.start_span(name, attributes=_attributes(kind, attrs), start_time=started_ns)
        past.end(end_time=ended_ns or time.time_ns())


@asynccontextmanager
async def slot(semaphore, name: str) -> AsyncIterator[None]:
    """`async with semaphore`, plus a 'queue' span if we had to wait more than SHOW_QUEUE_AFTER_MS for it."""
    started = time.time_ns()
    await semaphore.acquire()
    try:
        ended = time.time_ns()
        if (ended - started) / 1e6 >= SHOW_QUEUE_AFTER_MS:
            record_past(f"queue: {name}", "queue", started, ended)
        yield
    finally:
        semaphore.release()


@dataclass
class JobTrace:
    """What trace_job() hands back: the trace id, and after the block, its finished spans."""
    trace_id: int = 0
    spans: list = field(default_factory=list)


@contextmanager
def trace_job(name: str, **attrs) -> Iterator[JobTrace]:
    """A NEW trace (a root span, even if a span is current) whose spans are kept for the caller to save."""
    result = JobTrace()
    try:
        with _tracer.start_as_current_span(name, context=otel_context.Context(),
                                           attributes=_attributes("job", attrs)) as root:
            result.trace_id = root.get_span_context().trace_id
            if _collector is not None and root.is_recording():
                _collector.watch(result.trace_id)
            yield result
    finally:
        # the root span has ended now (its on_end ran): every span of the trace is in the collector
        if _collector is not None and result.trace_id:
            result.spans = _collector.take(result.trace_id)


def to_rows(spans: list) -> list[dict]:
    """Finished OpenTelemetry spans -> plain rows for the job_spans table, times in ms from the trace's start.
    Sorted by start, so a parent always comes before its children."""
    if not spans:
        return []
    origin = min(s.start_time for s in spans)
    rows = []
    for s in sorted(spans, key=lambda s: (s.start_time, -(s.end_time or s.start_time))):
        attrs = {k: v for k, v in (s.attributes or {}).items() if k != KIND}
        status = "error" if s.status.status_code == StatusCode.ERROR else "ok"
        if status == "error" and s.status.description:
            attrs.setdefault("error", s.status.description)
        rows.append({
            "span_id": f"{s.context.span_id:016x}",
            "parent_id": f"{s.parent.span_id:016x}" if s.parent is not None else None,
            "name": s.name[:200],
            "kind": str((s.attributes or {}).get(KIND, "stage"))[:20],
            "start_ms": round((s.start_time - origin) / 1e6),
            "duration_ms": max(0, round(((s.end_time or s.start_time) - s.start_time) / 1e6)),
            "status": status,
            "attrs": {k: (list(v) if isinstance(v, tuple) else v) for k, v in attrs.items()},
        })
    return rows
