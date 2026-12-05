import { describe, expect, it } from "vitest";
import { prepareProgress } from "./prepareProgress";

describe("prepareProgress", () => {
  it("a research run that has not reached preparing is still researching", () => {
    expect(prepareProgress(["searching PubMed...", "screening 40 of 287 abstracts"], "research"))
      .toEqual({ stage: "research", papers: null, passages: null, indexed: null });
  });

  it("an index job starts by splitting the papers", () => {
    expect(prepareProgress([], "index").stage).toBe("split");
  });

  it("reads the papers, passages and passages indexed so far", () => {
    const lines = ["saved the report", "preparing 9 papers for questions (412 passages)...", "embedded 120 of 412 passages..."];
    expect(prepareProgress(lines, "research")).toEqual({ stage: "index", papers: 9, passages: 412, indexed: 120 });
  });

  it("is ready once the job says so", () => {
    expect(prepareProgress(["preparing 1 paper for questions (12 passages)...", "ready for questions"], "index").stage)
      .toBe("ready");
  });
});
