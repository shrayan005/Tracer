// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { JobTimeline, TimelineSpan } from "../api/types";
import { TimelineView } from "./JobTimeline";

const span = (span_id: string, parent_id: string | null, name: string, kind: string, start_ms: number,
              duration_ms: number, extra: Partial<TimelineSpan> = {}): TimelineSpan =>
  ({ span_id, parent_id, name, kind, start_ms, duration_ms, status: "ok", attrs: {}, ...extra });

const timeline: JobTimeline = {
  job_id: 42, kind: "research", status: "done",
  spans: [
    span("r", null, "job research", "job", 0, 100_000),
    span("d", "r", "discovery", "stage", 0, 20_000),
    span("k", "r", "ranking", "stage", 20_000, 70_000),
    span("w", "k", "wait: embedding quota pacing", "wait", 20_000, 60_000, { attrs: { in_window: 90 } }),
    span("e", "k", "embed 89 texts", "embed", 80_000, 2_000),
    span("a", "d", "groq #1", "attempt", 1_000, 300, { status: "error", attrs: { error: "429" } }),
    span("tiny", "d", "GET openalex", "http", 2_000, 100),
  ],
  summary: {
    total_ms: 100_000, llm_ms: 10_000, http_ms: 8_000, embed_ms: 2_000, wait_ms: 60_000, queue_ms: 0, other_ms: 20_000,
    llm_calls: 12, llm_attempts: 13, failed_attempts: 1,
    stages: [{ label: "discovery", ms: 20_000, count: 1 }, { label: "ranking", ms: 70_000, count: 1 }],
    waits: [{ label: "embedding quota pacing", ms: 60_000, count: 1 }],
    slowest: [],
  },
};

afterEach(cleanup);

describe("TimelineView", () => {
  it("says where the time went and why the job waited", () => {
    render(<TimelineView timeline={timeline} />);
    expect(screen.getByText(/12 AI requests/)).toBeTruthy();
    expect(screen.getByText(/1 failed/)).toBeTruthy();
    expect(screen.getByText("Rate-limit waits")).toBeTruthy();
    expect(screen.queryByText("Slot waits")).toBeNull();          // 0 ms: not shown
    expect(screen.getByText(/embedding quota pacing \(1 min 0s\)/)).toBeTruthy();
  });

  it("draws the main bars, then everything on request", () => {
    render(<TimelineView timeline={timeline} />);
    const rows = () => screen.getAllByRole("listitem").map((r) => r.textContent ?? "");
    expect(rows().some((t) => t.startsWith("wait: embedding quota pacing"))).toBe(true);
    expect(rows().some((t) => t.includes("groq #1 ✗"))).toBe(true);           // a failure is always shown
    expect(rows().some((t) => t.startsWith("GET openalex"))).toBe(false);      // 0.1% of the job: hidden
    fireEvent.click(screen.getByRole("button", { name: /Show everything \(6\)/ }));
    expect(rows().some((t) => t.startsWith("GET openalex"))).toBe(true);
    const bar = screen.getAllByRole("listitem")[2].querySelector(".tl-bar") as HTMLElement;
    expect(bar.className).toContain("k-wait");
    expect(bar.style.left).toBe("20%");
    expect(bar.style.width).toBe("60%");
  });
});
