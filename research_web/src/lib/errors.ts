// What kind of failure an API error is, for the user: the same rules for every place that shows one.
import { ApiError } from "../api/client";

/** limit: 429 (budget used up, the AI busy or rate-limited) or 503 (the AI unavailable): wait and try again.
 *  conflict: 409 (something is already running, or not ready yet). other: anything else. */
export type ErrorKind = "limit" | "conflict" | "other";

export function errorKind(error: unknown): ErrorKind {
  if (!(error instanceof ApiError)) return "other";
  if (error.status === 429 || error.status === 503) return "limit";
  if (error.status === 409) return "conflict";
  return "other";
}

/** "the budget is used up" -> "The budget is used up." (backend messages are lower-case fragments). */
export function asSentence(text: string): string {
  const t = text.trim();
  if (!t) return t;
  const ended = /[.!?]$/.test(t) ? t : `${t}.`;
  return ended.charAt(0).toUpperCase() + ended.slice(1);
}
