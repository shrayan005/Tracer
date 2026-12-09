// Login helpers (9 Dec 2026): where to go after logging in, the Google button's link, and the sentences for
// the short codes the Google callback sends back (/login?error=expired). The page shows only OUR sentences,
// never text from the URL: a crafted link can't put its own words on the login page.

export const DEFAULT_NEXT = "/app";
export const MIN_PASSWORD = 10; // the backend's rule (auth_service.py)

/** A path inside this site, else /app. Same rule as the backend's safe_next: never "//evil.example". */
export function safeNext(path: string | null | undefined): string {
  if (!path || !path.startsWith("/") || path.startsWith("//") || /[\\\r\n]/.test(path)) return DEFAULT_NEXT;
  return path;
}

/** Not a fetch: the browser itself goes there (a full page visit), then on to Google and back. */
export function googleStartUrl(next: string | null | undefined): string {
  return `/api/auth/google/start?next=${encodeURIComponent(safeNext(next))}`;
}

const GOOGLE_ERRORS: Record<string, string> = {
  cancelled: "Google sign-in was cancelled.",
  expired: "That sign-in took too long or was already used. Please try again.",
  failed: "Google sign-in didn't work. Please try again.",
  unverified: "Google hasn't verified that email address, so it can't be used here.",
  closed: "Sign-up is closed. Ask the admin for an account.",
  rate_limited: "Too many sign-ups from your network. Please try again later.",
  disabled: "This account is disabled.",
  taken: "This email's account is linked to a different Google account.",
  not_configured: "Google sign-in isn't set up on this server.",
};

/** The sentence for a ?error= code; an unknown code gets the general one. */
export function loginErrorMessage(code: string | null | undefined): string | null {
  if (!code) return null;
  return GOOGLE_ERRORS[code] ?? GOOGLE_ERRORS.failed;
}

/** The hint under a new password: how many characters are still missing. */
export function passwordHint(password: string): { ok: boolean; text: string } {
  const missing = MIN_PASSWORD - password.length;
  if (missing <= 0) return { ok: true, text: "Long enough" };
  return { ok: false, text: password ? `${missing} more character${missing === 1 ? "" : "s"}` : `At least ${MIN_PASSWORD} characters` };
}
