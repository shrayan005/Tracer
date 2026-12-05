import { describe, expect, it } from "vitest";
import type { LlmProviderStatus } from "../api/types";
import { llmPollMs, llmSummary } from "./llmStatus";

const ok = (provider: string): LlmProviderStatus =>
  ({ provider, model: "m", state: "ok", kind: null, seconds_left: 0, until: null, message: `${provider}: ok` });
const blocked = (provider: string, kind: LlmProviderStatus["kind"], seconds: number, message: string): LlmProviderStatus =>
  ({ provider, model: "m", state: "blocked", kind, seconds_left: seconds, until: "2026-12-05T12:00:00Z", message });

describe("AI provider status", () => {
  it("shows nothing while every provider is ok (or the list is not loaded)", () => {
    expect(llmSummary([ok("gemini"), ok("groq")])).toEqual({ severity: "ok", headline: null, blocked: [] });
    expect(llmSummary(undefined).severity).toBe("ok");
    expect(llmSummary([]).severity).toBe("ok");
  });

  it("lists each blocked provider's message when some are blocked", () => {
    const s = llmSummary([blocked("gemini", "day", 2520, "gemini: daily limit reached, free again in about 42 min"), ok("groq")]);
    expect(s.severity).toBe("some");
    expect(s.headline).toMatch(/paused/);
    expect(s.blocked).toEqual([{ provider: "gemini", message: "gemini: daily limit reached, free again in about 42 min" }]);
  });

  it("is a warning when all are blocked", () => {
    const s = llmSummary([blocked("gemini", "day", 2520, "gemini: daily limit reached"), blocked("groq", "dead", 0, "")]);
    expect(s.severity).toBe("all");
    expect(s.headline).toMatch(/all at their limits/);
    expect(s.blocked.map((b) => b.message)).toEqual(["gemini: daily limit reached", "groq: unavailable"]);
  });

  it("asks again sooner when a block ends before the next 30 s poll", () => {
    expect(llmPollMs(undefined)).toBe(30_000);
    expect(llmPollMs([ok("gemini")])).toBe(30_000);
    expect(llmPollMs([blocked("gemini", "day", 2520, "")])).toBe(30_000);
    expect(llmPollMs([blocked("groq", "minute", 11, "")])).toBe(12_000);
    expect(llmPollMs([blocked("groq", "minute", 1, "")])).toBe(5_000);     // never faster than every 5 s
    expect(llmPollMs([blocked("groq", "dead", 0, "")])).toBe(30_000);      // no end time: the normal pace
  });
});
