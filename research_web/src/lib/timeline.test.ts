import { describe as group, expect, it } from "vitest";
import type { TimelineSpan } from "../api/types";
import { depths, describe, formatMs, waterfall } from "./timeline";

const span = (span_id: string, parent_id: string | null, name: string, kind: string, start_ms: number,
              duration_ms: number, extra: Partial<TimelineSpan> = {}): TimelineSpan =>
  ({ span_id, parent_id, name, kind, start_ms, duration_ms, status: "ok", attrs: {}, ...extra });

const SPANS = [
  span("r", null, "job research", "job", 0, 10_000),
  span("d", "r", "discovery", "stage", 0, 4_000),
  span("h", "d", "GET openalex", "http", 0, 50),                  // too short to draw (0.5%)
  span("l", "d", "llm plan", "llm", 100, 3_000),
  span("a", "l", "groq #1", "attempt", 100, 40, { status: "error", attrs: { error: "429" } }),
  span("w", "l", "wait: retry backoff", "wait", 140, 20),
  span("x", "a", "deep", "stage", 100, 5_000),                      // depth 4: hidden at maxDepth 3
];

group("timeline layout", () => {
  it("knows how deep each span is", () => {
    const d = depths(SPANS);
    expect([d.get("r"), d.get("d"), d.get("l"), d.get("a"), d.get("x")]).toEqual([0, 1, 2, 3, 4]);
  });

  it("draws long spans, failures and waits, but not tiny ones or the job itself", () => {
    const rows = waterfall(SPANS, 10_000);
    expect(rows.map((r) => r.name)).toEqual(["discovery", "llm plan", "groq #1", "wait: retry backoff"]);
    const llm = rows[1];
    expect(llm.left).toBe(1);                 // starts at 1% of the job
    expect(llm.width).toBe(30);
    expect(rows[3].width).toBe(0.3);          // a very short bar is still visible
  });

  it("formats durations and hover text", () => {
    expect(formatMs(870)).toBe("0.9s");
    expect(formatMs(61_000)).toBe("1 min 1s");
    const text = describe(span("a", "l", "groq #2", "attempt", 0, 2500,
                               { attrs: { input_tokens: 900, output_tokens: 100 } }));
    expect(text).toContain("groq #2 · AI provider call · 2.5s");
    expect(text).toContain("900 in + 100 out tokens");
    expect(describe(SPANS[4])).toContain("failed: 429");
  });
});
