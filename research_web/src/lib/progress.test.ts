import { describe, expect, it } from "vitest";
import { clock, estimateFor, formatElapsed, humanize, nowFrom, readRun, stageOf } from "./progress";

// the messages of a real run (job 3009, 3 Dec 2026), in order
const MESSAGES = [
  "planning and searching the academic sources...",
  "round 1: 80 papers from 6 queries",
  "search agent: titles use wording no query searched yet: mindfulness nursing students exam anxiety; mindfulness test anxiety university students",
  'round 2: searching "mindfulness nursing students exam anxiety", "mindfulness test anxiety university students"',
  "round 2: +27 new papers",
  "citations: 12 best papers' references and citing papers, +197 new papers",
  "found 330 unique papers in 15.6s",
  "comparing up to 150 papers with the brief (embeddings)...",
  "9 of 60 papers had no abstract: 4 filled in (4 from PubMed)",
  "screening papers 1-20 of 60 with the LLM...",
  "screening papers 21-30 of 60 with the LLM...",
  "43 relevant papers already: skipped screening the other 10",
  "looking for free full texts of the best 12 papers...",
  "full text for 5 of 10 selected papers (1 swapped in for slightly better abstract-only ones)",
  "preparing the 10 papers for questions at the same time...",
  "reading 10 selected papers (summary, claims and study quality)...",
  "analysing 10 papers (10 reused)...",
  "connecting the papers...",
  "finding gaps in the evidence...",
  "saved",
  "preparing 10 papers for questions (232 passages)...",
  "embedded 67 of 232 passages...",
  "ready for questions",
];

const START = Date.parse("2026-12-03T08:40:06Z");
const job = (upto: number, status: "queued" | "running" | "done" | "failed" = "running") => ({
  status, created_at: "2026-12-03T08:40:06Z", started_at: status === "queued" ? null : "2026-12-03T08:40:06Z",
  progress: MESSAGES.slice(0, upto).map((message, i) => ({ message, at: new Date(START + i * 4000).toISOString() })),
});

describe("stageOf", () => {
  it("puts every known message in its stage", () => {
    expect(MESSAGES.map(stageOf)).toEqual([
      "plan", "search", "search", "search", "search", "search", "search",
      "screen", "screen", "screen", "screen", "screen",
      "read", "read", "read", "read",
      "report", "report", "report", "report", "report", "report", "report",
    ]);
  });
  it("doesn't guess for a message it doesn't know", () => {
    expect(stageOf("note: something odd happened")).toBeNull();
  });
});

describe("readRun", () => {
  it("while searching: plan done, search current, papers so far", () => {
    const run = readRun(job(5));
    expect(run.states).toEqual(["done", "current", "todo", "todo", "todo"]);
    expect(run.counts).toMatchObject({ planned: 6, queries: 8, sofar: 107 });
    expect(run.now.text).toBe("Search round 2 added 27 papers");
    expect(run.now.detail).toBe("107 papers so far");
  });

  it("while screening: the batch being screened doesn't count yet, and there is a fraction", () => {
    const run = readRun(job(11));
    expect(run.states).toEqual(["done", "done", "current", "todo", "todo"]);
    expect(run.counts).toMatchObject({ found: 330, prefiltered: 60, screened: 20 });
    expect(run.now.text).toBe("Screening abstracts 21–30 of 60");
    expect(run.now.fraction).toBeCloseTo(20 / 60);
  });

  it("when done: every stage done and the whole funnel", () => {
    const run = readRun(job(MESSAGES.length, "done"));
    expect(run.states.every((s) => s === "done")).toBe(true);
    expect(run.counts).toMatchObject({ found: 330, prefiltered: 60, screened: 30, relevant: 43, selected: 10, fullText: 5 });
    expect(run.ready).toBe(true);
    expect(run.log).toHaveLength(MESSAGES.length);
    expect(run.log[1]).toMatchObject({ text: "Round 1: 80 papers from 6 queries", offsetS: 4, stage: "search" });
  });

  it("when failed: the stage it stopped in is marked failed", () => {
    const run = readRun(job(10, "failed"));
    expect(run.states).toEqual(["done", "done", "failed", "todo", "todo"]);
    expect(run.counts.screened).toBe(20);                     // a finished run: its last batch counts
  });

  it("queued or just started", () => {
    expect(readRun(job(0, "queued")).states).toEqual(["todo", "todo", "todo", "todo", "todo"]);
    expect(readRun(job(0, "queued")).now.text).toMatch(/Waiting/);
    expect(readRun(job(0)).states[0]).toBe("current");
  });

  it("preparing for questions: passages as a fraction", () => {
    const run = readRun(job(22));
    expect(run.now).toMatchObject({ stage: "report", text: "Preparing the papers for questions", detail: "67 of 232 passages" });
    expect(run.now.fraction).toBeCloseTo(67 / 232);
  });

  it("an unknown message keeps the stage it came in", () => {
    const run = readRun({ ...job(8), progress: [...job(8).progress!, { message: "note: a source timed out", at: "2026-12-03T08:41:00Z" }] });
    expect(run.log.at(-1)).toMatchObject({ stage: "screen", text: "Note: a source timed out" });
    expect(run.states[2]).toBe("current");
  });
});

describe("humanize", () => {
  it("rewrites the technical lines, keeping their facts", () => {
    expect(humanize(MESSAGES[3])).toEqual({
      text: "Round 2: searching 2 more queries",
      detail: "mindfulness nursing students exam anxiety · mindfulness test anxiety university students",
    });
    expect(humanize(MESSAGES[2]).text).toBe("Search check: titles use wording no query has searched yet");
    expect(humanize(MESSAGES[9]).text).toBe("Screening abstracts 1–20 of 60");
    expect(humanize("connecting the papers...").text).toBe("Connecting the papers");
    expect(humanize("Writing 2/4: Methods").text).toBe("Writing 2/4: Methods");   // a draft's line: as it was
  });
});

describe("small helpers", () => {
  it("formats times and estimates", () => {
    expect(formatElapsed(42)).toBe("42s");
    expect(formatElapsed(95)).toBe("1m 35s");
    expect(clock(5)).toBe("0:05");
    expect(clock(95)).toBe("1:35");
    expect(estimateFor(15).time).toBe("3–8 min");
    expect(estimateFor(undefined).time).toBe("2–5 min");      // runs from before the choice: 10 papers
    expect(nowFrom("", {}).text).toBe("Starting the run");
  });
});
