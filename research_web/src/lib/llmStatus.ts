// The AI providers' circuit breaker, as the sidebar shows it (GET /api/llm/status, polled by useLlmStatus).
import type { LlmProviderStatus } from "../api/types";

/** ok = every provider answers; some = work goes to the others; all = new work fails until one is free. */
export type LlmSeverity = "ok" | "some" | "all";

export type LlmSummary = {
  severity: LlmSeverity;
  /** One line for the whole state (null when all is well: the sidebar then shows nothing). */
  headline: string | null;
  /** The blocked providers, each with the server's user-safe message ("gemini: daily limit reached, ..."). */
  blocked: { provider: string; message: string }[];
};

export function llmSummary(list: LlmProviderStatus[] | undefined): LlmSummary {
  const blocked = (list ?? []).filter((p) => p.state === "blocked")
    .map((p) => ({ provider: p.provider, message: p.message || `${p.provider}: unavailable` }));
  if (!list?.length || !blocked.length) return { severity: "ok", headline: null, blocked: [] };
  if (blocked.length === list.length) {
    return { severity: "all", headline: "AI providers are all at their limits: new work will fail until one is free", blocked };
  }
  return { severity: "some", headline: "Some AI providers are paused; work goes to the others", blocked };
}

const POLL_MS = 30_000;

/** Ask every 30 s; sooner when a block ends before that, so the warning goes away when the provider is free. */
export function llmPollMs(list: LlmProviderStatus[] | undefined): number {
  const ends = (list ?? []).filter((p) => p.state === "blocked" && p.seconds_left > 0).map((p) => p.seconds_left);
  if (!ends.length) return POLL_MS;
  return Math.min(POLL_MS, Math.max(5_000, (Math.min(...ends) + 1) * 1000));
}
