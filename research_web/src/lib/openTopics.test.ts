import { describe, expect, it } from "vitest";
import { claimFor, parseSaved } from "./openTopics";

const tabs = [{ id: 1, title: "Caffeine" }, { id: 2, title: "Sleep" }];

describe("parseSaved", () => {
  it("reads owner and tabs", () => {
    expect(parseSaved(JSON.stringify({ owner: 7, topics: tabs }))).toEqual({ owner: 7, topics: tabs });
  });

  it("gives a list saved before owners were stored no owner", () => {
    expect(parseSaved(JSON.stringify(tabs))).toEqual({ owner: null, topics: tabs });
  });

  it("survives nothing saved, broken JSON and bad entries", () => {
    expect(parseSaved(null)).toEqual({ owner: null, topics: [] });
    expect(parseSaved("{oops")).toEqual({ owner: null, topics: [] });
    expect(parseSaved(JSON.stringify({ owner: "7", topics: [{ id: "x" }, tabs[0]] })))
      .toEqual({ owner: null, topics: [tabs[0]] });
  });

  it("keeps at most 8 tabs", () => {
    const many = Array.from({ length: 12 }, (_, i) => ({ id: i, title: `t${i}` }));
    expect(parseSaved(JSON.stringify({ owner: 1, topics: many })).topics).toHaveLength(8);
  });
});

describe("claimFor", () => {
  it("keeps the user's own tabs", () => {
    const own = { owner: 7, topics: tabs };
    expect(claimFor(own, 7)).toBe(own);
  });

  it("drops another user's tabs", () => {
    expect(claimFor({ owner: 7, topics: tabs }, 8)).toEqual({ owner: 8, topics: [] });
  });

  it("drops tabs with no owner (saved before owners were stored)", () => {
    expect(claimFor({ owner: null, topics: tabs }, 7)).toEqual({ owner: 7, topics: [] });
  });
});
