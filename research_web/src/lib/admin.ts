// Pure helpers for the admin panel: budgets as meters, the usage chart's days and axis, user search, and
// the admin log in words. The panel speaks in tokens only, never dollars (11 Dec 2026).
import type { ActionCost, ActionCosts, AdminAction, AdminUser, Budget, DayUsage } from "../api/types";
import { compactTokens } from "./format";

export type BudgetView = {
  text: string;                       // "1.2M / 2M tokens", "25% used", "250k tokens each"
  share: number | null;               // 0..1 of the limit used; null = nothing to draw (no limit, or no single use)
  level: "" | "high" | "full";        // the meter's fill: from 80% "high" (warning), from 100% "full" (danger)
};

/** One daily budget as a meter. The per-user budget has no single "used" (each user has their own).
 *  A budget the server keeps in dollars (a paid provider) shows only the share used, never the amount. */
export function budgetView(b: Budget): BudgetView {
  const used = b.used ?? null;
  const limit = b.limit ?? null;
  const money = b.unit === "usd";
  if (used === null) {
    const text = !limit ? "no limit" : money ? "a limit each" : `${compactTokens(limit)} tokens each`;
    return { text, share: null, level: "" };
  }
  if (!limit) return { text: money ? "no limit" : `${compactTokens(used)} tokens · no limit`, share: null, level: "" };
  const share = Math.min(1, used / limit);
  const text = money ? `${Math.round(share * 100)}% used` : `${compactTokens(used)} / ${compactTokens(limit)} tokens`;
  return { text, share, level: share >= 1 ? "full" : share >= 0.8 ? "high" : "" };
}

/** Every action the panel lists, in the order an admin thinks of them. One that didn't run in the period still
 *  gets a row ("not run"), so the list never changes shape with the data. */
export const KNOWN_ACTIONS: [string, string][] = [
  ["research", "Research run"], ["ask", "Ask question"], ["ideas", "Research ideas"],
  ["draft_outline", "Draft outline"], ["draft_write", "Draft writing"], ["upload", "PDF upload"],
  ["analyze", "Analysis"], ["index", "Prepare for Ask"],
];

/** The rows of the "tokens per action" table: actions that ran, most typical tokens first, then the known ones
 *  that didn't run (count 0) in their usual order. */
export function costRows(actions: ActionCost[]): ActionCost[] {
  const ran = [...actions].filter((a) => a.count > 0).sort((a, b) => b.median_tokens - a.median_tokens);
  const seen = new Set(ran.map((a) => a.action));
  const missing = KNOWN_ACTIONS.filter(([key]) => !seen.has(key)).map(([action, label]) => ({
    action, label, count: 0, median_tokens: 0, low_tokens: 0, high_tokens: 0, median_calls: 0, failed_share: 0,
    estimated: action === "ask",
  }));
  return [...ran, ...missing];
}

/** "38k–47k"; one value when the range is a point (one action, or all the same). */
export function tokenRange(low: number, high: number): string {
  return low === high ? compactTokens(low) : `${compactTokens(low)}–${compactTokens(high)}`;
}

const STEP_LABELS: Record<string, string> = {
  plan: "Plan searches", screen: "Screen candidates", read: "Read papers", connect: "Connect papers",
  gaps: "Find gaps", embed: "Embeddings", summarize: "Summarise", analyze: "Analyse", search_review: "Review searches",
  criteria: "Screening criteria",
};

/** A research run's step (an LLM purpose) in words. */
export function stepLabel(step: string): string {
  return STEP_LABELS[step] ?? step.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** The research card's lead, in words: [typical tokens, usual range, the biggest step, its share], or null. */
export function researchLead(costs: ActionCosts): { typical: string; range: string; step: string; share: number } | null {
  const run = costs.actions.find((a) => a.action === "research" && a.count > 0);
  const biggest = costs.research_steps[0];
  if (!run || !biggest) return null;
  return { typical: compactTokens(run.median_tokens), range: tokenRange(run.low_tokens, run.high_tokens),
           step: stepLabel(biggest.step).toLowerCase(), share: Math.round(biggest.share * 100) };
}

/** One day of the usage chart: every provider added up, the providers kept for the tooltip. */
export type DayTotal = {
  day: string;                        // YYYY-MM-DD (UTC)
  tokens: number;
  calls: number;
  failed: number;
  providers: { provider: string; tokens: number }[];
};

/** The last `days` UTC days ending `today`, oldest first; a day with no calls is a zero (never a gap). */
export function dailyTotals(rows: DayUsage[], days: number, today: Date = new Date()): DayTotal[] {
  const end = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  const out: DayTotal[] = [];
  for (let i = days - 1; i >= 0; i--) {
    const day = new Date(end - i * 86_400_000).toISOString().slice(0, 10);
    out.push({ day, tokens: 0, calls: 0, failed: 0, providers: [] });
  }
  const byDay = new Map(out.map((d) => [d.day, d]));
  for (const r of rows) {
    const d = byDay.get(r.day);
    if (!d) continue;
    d.tokens += r.tokens;
    d.calls += r.calls;
    d.failed += r.failed;
    if (r.tokens) d.providers.push({ provider: r.provider, tokens: r.tokens });
  }
  for (const d of out) d.providers.sort((a, b) => b.tokens - a.tokens);
  return out;
}

/** A clean top for a value axis and its ticks: 0, step, 2*step... with step 1/2/2.5/5 × 10^n (4 steps or fewer). */
export function axisTicks(max: number): number[] {
  if (max <= 0) return [0, 1];
  const rough = max / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough)!;
  const ticks = [];
  for (let t = 0; t < max + step; t += step) ticks.push(Math.round(t * 1e6) / 1e6);
  return ticks;
}

/** Axis labels: in full under 10,000, compact past it (10K, 2.5M), one style per axis. */
export function axisLabel(value: number, axisMax: number): string {
  if (value === 0 || axisMax < 10_000) return value.toLocaleString("en-US");
  if (value >= 1_000_000) return `${+(value / 1_000_000).toFixed(1)}M`;
  return `${+(value / 1000).toFixed(1)}K`;
}

/** "Dec 11" for a YYYY-MM-DD day (read as UTC, so it never shifts a day in another timezone). */
export function shortDay(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}

export type UserFilter = "all" | "active" | "locked";

/** The users matching the search box (email or name, any case) and the status filter. */
export function filterUsers(users: AdminUser[], query: string, filter: UserFilter): AdminUser[] {
  const q = query.trim().toLowerCase();
  return users.filter((u) => (filter === "all" || (filter === "locked") === !u.is_active)
    && (!q || u.email.toLowerCase().includes(q) || (u.display_name ?? "").toLowerCase().includes(q)));
}

/** The circle next to a user: the first letter of their name, else of their email. */
export function initial(u: { email: string; display_name?: string | null }): string {
  return (u.display_name?.trim() || u.email).charAt(0).toUpperCase();
}

const ACTIONS: Record<string, string> = {
  lock: "locked",
  unlock: "unlocked",
  end_sessions: "signed out",
  disconnect_app: "disconnected an app of",
  retry_job: "retried a job of",
  unblock: "unblocked",
  admin_create: "created the admin",
  admin_set_password: "set a new password for the admin",
  admin_disable: "disabled the admin",
  admin_enable: "enabled the admin",
};

/** "root@x.org locked ana@x.org"; the server's CLI acts as "Server CLI". */
export function actionText(a: AdminAction): string {
  return `${a.admin_email ?? "Server CLI"} ${ACTIONS[a.action] ?? a.action.replace(/_/g, " ")} ${a.target}`;
}

/** Which actions read as a warning in the log (they take something away from someone). */
export const isRestrictive = (action: string) =>
  ["lock", "end_sessions", "disconnect_app", "admin_disable"].includes(action);

/** Where to go after the admin login: only a page of the admin panel (never another site, never the research app). */
export function safeAdminNext(next: string | null): string {
  if (!next || !next.startsWith("/admin") || next.startsWith("/admin/login") || next.includes("//")) return "/admin";
  return next;
}
