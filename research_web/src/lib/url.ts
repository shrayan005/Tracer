// Links from paper metadata (OpenAlex, Unpaywall, an uploaded PDF's text...) are data from outside: a
// "javascript:" or "data:" URL in an href would run in our page when clicked. Only web links get through.

/** The URL if it is an absolute http(s) link, else null (show no link at all). */
export function safeUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const url = new URL(raw.trim());
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;                                     // not an absolute URL
  }
}
