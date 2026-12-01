import { describe, expect, it } from "vitest";
import { toLocateResult } from "./documents";

describe("toLocateResult", () => {
  it("keeps drawable rects and real pages, and always gives a list of matches", () => {
    expect(toLocateResult({ page_count: 3, method: "none" })).toEqual({ page_count: 3, method: "none", matches: [] });
    const result = toLocateResult({
      page_count: 9, method: "exact", matches: [
        { page: 2, score: 1, rects: [[0.1, 0.2, 0.3, 0.25], [0.1, 0.3], [0, Number.NaN, 1, 1]] },
        { page: 0, score: 1, rects: [[0, 0, 1, 1]] },
      ],
    });
    expect(result.matches).toEqual([{ page: 2, score: 1, rects: [[0.1, 0.2, 0.3, 0.25]] }]);
  });
});
