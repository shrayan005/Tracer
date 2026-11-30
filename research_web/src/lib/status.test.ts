import { describe, expect, it } from "vitest";
import { isActive, jobsPollMs, withJob } from "./status";

const job = (id: number, kind: string, status: string) => ({ id, kind, status });

describe("jobs followed by the uploads stream", () => {
  it("puts a pushed job into the cached list, newest first", () => {
    const list = [job(5, "upload", "queued"), job(3, "research", "done")];
    expect(withJob(list, job(5, "upload", "running"))).toEqual([job(5, "upload", "running"), job(3, "research", "done")]);
    expect(withJob(list, job(6, "upload", "queued"))?.map((j) => j.id)).toEqual([6, 5, 3]);
    expect(withJob(undefined, job(6, "upload", "queued"))).toBeUndefined();     // not loaded: its fetch has it
  });

  it("polls the job list fast only for runs, not for PDFs the stream already follows", () => {
    expect(jobsPollMs([job(2, "research", "running"), job(1, "upload", "running")], true)).toBe(2000);
    expect(jobsPollMs([job(1, "upload", "running")], true)).toBe(false);       // the stream writes the list
    expect(jobsPollMs([job(1, "upload", "queued")], false)).toBe(15_000);      // no stream open: the sidebar only
    expect(jobsPollMs([job(1, "upload", "done")], false)).toBe(false);
    expect(jobsPollMs(undefined, false)).toBe(false);
    expect(isActive(job(1, "upload", "queued"))).toBe(true);
  });
});
