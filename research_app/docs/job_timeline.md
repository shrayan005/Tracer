# Job timelines (tracing)

Every background job (research, analyze, index, upload, draft; since 4 Dec also ideas) records a **timeline**: what ran, when, for how
long, and when it was waiting instead of working. Built 1 Dec 2026 with OpenTelemetry.

- **See it:** `python -m app.cli jobs timeline 42` · web: the job's panel → *Details: timeline and AI calls per step*
- **API:** `GET /api/jobs/{id}/timeline` (only your own jobs; saved when the job ends)
- **Code:** `app/common/tracing.py` (spans), `app/services/timeline.py` (summary), table `job_spans`
- **Turn off:** `TRACING_ENABLED=false`

## The words

| Word | Meaning |
|---|---|
| trace | one job, start to end |
| span | one timed piece of work inside it. Spans form a tree: `job → screening → llm screen → groq #2` |
| kind | what the time was spent on: `stage`, `llm`, `attempt`, `http`, `embed`, **`wait`**, **`queue`** |

`wait` and `queue` are time spent *doing nothing*:

- **wait:** a provider asked us to slow down (Retry-After, retry backoff, the embedding quota pacer)
- **queue:** our own concurrency limit (a `Semaphore`) had no free slot

These two show where a different design could win time back.

## How a span finds its parent

OpenTelemetry keeps "the current span" in a `ContextVar`. That's the same idea as `run_scope` in
`run_context.py`. Code deep in the gateway just opens a span, and it nests under whatever stage is running.
This also works inside `asyncio.gather` tasks, because each task copies the context it was created in.

## Overlaps count once

Six searches running at once for 3 s each take 3 s of the job, not 18 s. Every number in the summary is the
**union** of intervals (`union_ms` in `timeline.py`), so no row is ever longer than the job.

With the flow pipeline (on since 8 Dec 2026) the timeline shows overlapping per-paper spans, `paper N: full text`
and `paper N: read`, inside the "full text" stage: early readings happen there, so "summaries" only measures the
readings left after the final pick (often 0–1 s when most picks have full text).

## What the first real timeline found (job 2582, 1 Dec 2026)

```
job 2582 · research · done · 3 min 36s
  LLM providers            24.3s  11%
  searches / downloads     24.6s  11%
  waiting: rate limits  2 min 30s  69%   <- embedding quota pacing, x3, all in "ranking"
```

- **69% of the run was sleeping on the embedding pacer.** A stale index job (#1677, queued on 30 Nov) started
  with the worker and used the same 90-texts-a-minute Gemini quota.
- **The pacer slept a full minute over a 1-text overflow:** 1 query text + a batch of 90 = 91 > 90.
  Fixed: `MinuteBudget.take_up_to` sends what fits now (89) and waits only for the rest. (10 Dec 2026: replaced by
  the app's one rate limiter, `RateLimiter.acquire_up_to("embed:gemini", ...)`, which does the same.)
- **The run looked stuck:** the progress said "comparing papers…" for 2.5 minutes. Fixed: any wait of 5 s or
  more now writes a progress line (`announce` in `common/progress.py`), for example
  "waiting 58s for the free embedding quota (90 of 90 texts this minute already used)".
- **Citation chasing ran its OpenAlex requests one after another** (10.1 s). The backward and forward steps
  now run at the same time, and so do the `works` batches: **3.6 s** in job 2606.

Job 2606 (same topic, about 10 minutes later) took 38 s. Most of that gain came from the **caches**:
embeddings and paper readings were reused from job 2582. Don't read it as the speed of a cold run.

## Optional: a standard viewer

To also send spans to Jaeger or Grafana Tempo, run `pip install opentelemetry-exporter-otlp` and set
`OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`. The `job_spans` table keeps working either way.
