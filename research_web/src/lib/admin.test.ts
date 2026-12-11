import { describe, expect, it } from "vitest";
import type { AdminUser } from "../api/types";
import {
  actionText, axisLabel, axisTicks, budgetView, costRows, dailyTotals, filterUsers, initial, researchLead, safeAdminNext,
  shortDay, stepLabel, tokenRange,
} from "./admin";

describe("budgetView", () => {
  it("draws a meter against the limit and colours it near and at the limit", () => {
    expect(budgetView({ name: "g", unit: "tokens", used: 500_000, limit: 2_000_000 }))
      .toEqual({ text: "500k / 2M tokens", share: 0.25, level: "" });
    expect(budgetView({ name: "g", unit: "usd", used: 0.85, limit: 1 }).level).toBe("high");
    expect(budgetView({ name: "g", unit: "usd", used: 1.4, limit: 1 })).toMatchObject({ share: 1, level: "full" });
  });

  it("shows a dollar budget as the share used, never the dollars", () => {
    expect(budgetView({ name: "gemini", unit: "usd", used: 0.25, limit: 1 }))
      .toEqual({ text: "25% used", share: 0.25, level: "" });
    expect(budgetView({ name: "gemini", unit: "usd", used: 0.25, limit: 1 }).text).not.toContain("$");
  });

  it("draws no meter without a limit, or for the per-user budget", () => {
    expect(budgetView({ name: "groq dollars", unit: "usd", used: 0.01, limit: null }))
      .toEqual({ text: "no limit", share: null, level: "" });
    expect(budgetView({ name: "each", unit: "tokens", used: null, limit: 250_000 }).text).toBe("250k tokens each");
  });
});

describe("dailyTotals", () => {
  const row = (day: string, provider: string, tokens: number) =>
    ({ day, provider, tokens, calls: 2, failed: 1, cost_usd: 0.5 });

  it("adds the providers of a day and fills the days with no calls with zeros", () => {
    const days = dailyTotals([row("2026-12-09", "groq", 100), row("2026-12-11", "groq", 50),
                              row("2026-12-11", "gemini", 300), row("2026-11-01", "groq", 9)],
                             3, new Date("2026-12-11T20:00:00Z"));
    expect(days.map((d) => [d.day, d.tokens, d.calls])).toEqual([
      ["2026-12-09", 100, 2], ["2026-12-10", 0, 0], ["2026-12-11", 350, 4]]);      // too old: left out
    expect(days[2].providers).toEqual([{ provider: "gemini", tokens: 300 }, { provider: "groq", tokens: 50 }]);
  });
});

describe("the value axis", () => {
  it("rounds up to clean steps", () => {
    expect(axisTicks(0)).toEqual([0, 1]);
    expect(axisTicks(9)).toEqual([0, 2.5, 5, 7.5, 10]);
    expect(axisTicks(130_000)).toEqual([0, 50_000, 100_000, 150_000]);
  });

  it("writes numbers in full under 10,000 and compact past it, one style per axis", () => {
    expect(axisLabel(2500, 7500)).toBe("2,500");
    expect(axisLabel(50_000, 150_000)).toBe("50K");
    expect(axisLabel(0, 150_000)).toBe("0");
    expect(axisLabel(2_500_000, 3_000_000)).toBe("2.5M");
  });

  it("names a UTC day the same in every timezone", () => {
    expect(shortDay("2026-12-01")).toBe("Dec 1");
  });
});

describe("users", () => {
  const u = (email: string, extra: Partial<AdminUser> = {}) => ({
    id: 1, email, display_name: null, created_at: "", is_active: true, has_password: true, has_google: false,
    tokens_today: 0, cost_today_usd: 0, jobs: 0, ...extra,
  }) as AdminUser;
  const all = [u("ana@x.org", { display_name: "Ana Lee" }), u("bo@x.org", { is_active: false })];

  it("searches email and name and filters by status", () => {
    expect(filterUsers(all, "LEE", "all").map((x) => x.email)).toEqual(["ana@x.org"]);
    expect(filterUsers(all, "", "locked").map((x) => x.email)).toEqual(["bo@x.org"]);
    expect(filterUsers(all, "bo", "active")).toEqual([]);
  });

  it("puts the name's first letter in the circle, else the email's", () => {
    expect(initial(all[0])).toBe("A");
    expect(initial({ email: "zed@x.org", display_name: " " })).toBe("Z");
  });
});

describe("actionText", () => {
  const base = { id: 1, created_at: "2026-12-11T09:00:00Z", detail: null };
  it("says who did what to whom", () => {
    expect(actionText({ ...base, admin_email: "a@x.org", action: "lock", target: "b@x.org" })).toBe("a@x.org locked b@x.org");
    expect(actionText({ ...base, admin_email: null, action: "admin_create", target: "a@x.org" }))
      .toBe("Server CLI created the admin a@x.org");
    expect(actionText({ ...base, admin_email: "a@x.org", action: "new_thing", target: "x" })).toBe("a@x.org new thing x");
  });
});

describe("safeAdminNext", () => {
  it("goes back only to a page of the admin panel", () => {
    expect(safeAdminNext("/admin/users/4?x=1")).toBe("/admin/users/4?x=1");
    for (const bad of [null, "", "https://evil.example", "//evil.example", "/app", "/admin/login", "/admin//evil"]) {
      expect(safeAdminNext(bad)).toBe("/admin");
    }
  });
});

describe("what one action costs", () => {
  const cost = (action: string, label: string, median: number, count = 3) =>
    ({ action, label, count, median_tokens: median, low_tokens: median / 2, high_tokens: median * 2, median_calls: 2,
       failed_share: 0, estimated: action === "ask" });

  it("lists the actions that ran, most tokens first, then every other known action as not run", () => {
    const rows = costRows([cost("ask", "Ask question", 3400), cost("research", "Research run", 42000)]);
    expect(rows.slice(0, 2).map((r) => r.action)).toEqual(["research", "ask"]);
    expect(rows.slice(2).map((r) => [r.action, r.count])).toEqual([
      ["ideas", 0], ["draft_outline", 0], ["draft_write", 0], ["upload", 0], ["analyze", 0], ["index", 0]]);
  });

  it("says a range in compact tokens, and one value when it is a point", () => {
    expect(tokenRange(38_244, 46_744)).toBe("38k–47k");
    expect(tokenRange(5471, 5471)).toBe("5.5k");
  });

  it("names the steps in words", () => {
    expect(stepLabel("read")).toBe("Read papers");
    expect(stepLabel("brand_new_step")).toBe("Brand new step");
  });

  it("sums a research run up in words, or says nothing without runs", () => {
    const costs = { days: 30, actions: [cost("research", "Research run", 42_494)], research_runs: 2,
                    research_steps: [{ step: "read", tokens: 31_840, calls: 5, share: 0.749 }] };
    expect(researchLead(costs)).toEqual({ typical: "42k", range: "21k–85k", step: "read papers", share: 75 });
    expect(researchLead({ ...costs, research_runs: 0, research_steps: [] })).toBeNull();
  });
});
