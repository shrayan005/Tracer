// A job's timeline (GET /api/jobs/{id}/timeline) laid out as a waterfall: which spans to show, how deep each
// one sits in the tree, and where its bar starts and ends (in % of the whole job). Pure: unit-tested.
import type { TimelineSpan } from "../api/types";

export type Row = TimelineSpan & { depth: number; left: number; width: number };

/** Each span's depth in the tree (the job itself = 0). Spans arrive parent-first (sorted by start). */
export function depths(spans: TimelineSpan[]): Map<string, number> {
  const depth = new Map<string, number>();
  for (const s of spans) depth.set(s.span_id, s.parent_id == null ? 0 : (depth.get(s.parent_id) ?? 0) + 1);
  return depth;
}

/** The rows to draw: not the job itself, at most `maxDepth` levels deep, and only spans long enough to see
 *  (at least `minShare` of the job) unless they failed or are waits (doing nothing is the point of the view). */
export function waterfall(spans: TimelineSpan[], totalMs: number, { maxDepth = 3, minShare = 0.01 } = {}): Row[] {
  const total = Math.max(totalMs, 1);
  const depth = depths(spans);
  return spans
    .filter((s) => s.parent_id != null)
    .map((s) => ({ ...s, depth: depth.get(s.span_id) ?? 1,
                   left: (s.start_ms / total) * 100, width: Math.max((s.duration_ms / total) * 100, 0.3) }))
    .filter((r) => r.depth <= maxDepth
      && (r.duration_ms / total >= minShare || r.status === "error" || r.kind === "wait"));
}

/** 870 -> "0.9s", 61_000 -> "1 min 1s" */
export function formatMs(ms: number): string {
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)}s`;
}

const KIND_LABEL: Record<string, string> = {
  stage: "step", llm: "AI request", attempt: "AI provider call", http: "search / download",
  embed: "embedding", wait: "waiting on a rate limit", queue: "waiting for a free slot",
};

/** The hover text of one bar: what it is, how long, and the useful details. */
export function describe(r: TimelineSpan): string {
  const a = (r.attrs ?? {}) as Record<string, unknown>;
  const bits = [`${r.name} · ${KIND_LABEL[r.kind] ?? r.kind} · ${formatMs(r.duration_ms)}`];
  if (typeof a.input_tokens === "number") bits.push(`${a.input_tokens.toLocaleString()} in + ${Number(a.output_tokens ?? 0).toLocaleString()} out tokens`);
  if (typeof a.query === "string") bits.push(`query: ${a.query}`);
  if (a.papers != null) bits.push(`${String(a.papers)} papers`);
  if (r.status === "error") bits.push(`failed${a.error ? `: ${String(a.error)}` : ""}`);
  return bits.join("\n");
}
