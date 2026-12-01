// What the PDF viewer shows for a citation, decided by plain functions (tested in pdfView.test.ts):
// which match to open on, what to say about the match quality, and when to fall back to the extracted text.
import type { LocateMatch, LocateMethod, LocateResult } from "../api/documents";

/** The matches in reading order (page, then top to bottom), so "next" moves down the document. */
export function orderMatches(matches: LocateMatch[]): LocateMatch[] {
  const top = (m: LocateMatch) => (m.rects.length ? Math.min(...m.rects.map((r) => Math.min(r[1], r[3]))) : 0);
  return matches.filter((m) => m.page >= 1).slice().sort((a, b) => a.page - b.page || top(a) - top(b));
}

/** The match to open on: the highest score; on a tie the earlier one in the document. -1 when there is none. */
export function bestMatch(ordered: LocateMatch[]): number {
  let best = -1;
  ordered.forEach((m, i) => {
    if (!m.rects.length) return;                      // nothing to highlight: only a page
    if (best < 0 || m.score > ordered[best].score) best = i;
  });
  if (best < 0 && ordered.length) best = 0;            // still better to open on its page than on page 1
  return best;
}

/** What the header says about the match. `tone` drives the colour; `offerText` adds "Show the text instead". */
export type MatchNote = { text: string | null; tone: "plain" | "info" | "warn"; offerText: boolean };

export function matchNote(method: LocateMethod | undefined): MatchNote {
  switch (method) {
    case "fuzzy": return { text: "Closest match", tone: "info", offerText: false };
    case "passage": return { text: "Showing the surrounding passage", tone: "info", offerText: false };
    case "none": return { text: "Couldn't place this quote in the PDF", tone: "warn", offerText: true };
    default: return { text: null, tone: "plain", offerText: false };     // exact (or not asked yet): nothing to add
  }
}

export const NO_PDF_NOTE = "No PDF available for this paper; showing the extracted text";

/** Where a citation's PDF stands: known (an id), known to be missing, or unknown (an answer saved before the
 *  backend sent `document_id`: ask the paper's document endpoint). */
export type PdfAvailability = { state: "available"; documentId: number } | { state: "missing" } | { state: "unknown" };

export function pdfAvailability(documentId: number | null | undefined, pdf: boolean | undefined): PdfAvailability {
  if (pdf === undefined) return { state: "unknown" };
  // a document can exist with pdf false (full text from PMC XML): only a PDF can be shown
  if (pdf && typeof documentId === "number") return { state: "available", documentId };
  return { state: "missing" };
}

export type ViewMode = "pdf" | "text";

/** The view a citation opens in, and the note to show. The PDF whenever there is one (even when the quote
 *  can't be placed: the page is still worth seeing, with a button to the text); the text when there is none. */
export function initialView(availability: PdfAvailability): { mode: ViewMode; note: string | null } {
  if (availability.state === "missing") return { mode: "text", note: NO_PDF_NOTE };
  return { mode: "pdf", note: null };
}

/** The page to open on: the chosen match's page, else 1. */
export function openingPage(result: LocateResult | undefined, ordered: LocateMatch[], active: number): number {
  const page = active >= 0 ? ordered[active]?.page : undefined;
  if (!page) return 1;
  return result?.page_count ? Math.min(page, result.page_count) : page;
}

/** Zoom steps around "fit width" (1). */
export const ZOOM_STEPS = [0.5, 0.67, 0.8, 1, 1.25, 1.5, 2, 2.5, 3] as const;

export function zoomStep(current: number, direction: 1 | -1): number {
  if (direction > 0) return ZOOM_STEPS.find((z) => z > current + 1e-6) ?? ZOOM_STEPS[ZOOM_STEPS.length - 1];
  return [...ZOOM_STEPS].reverse().find((z) => z < current - 1e-6) ?? ZOOM_STEPS[0];
}

/** A tiny least-recently-used cache (loaded PDF documents, per document id). `onEvict` frees what drops out. */
export class Lru<K, V> {
  private map = new Map<K, V>();
  constructor(private limit: number, private onEvict: (value: V, key: K) => void = () => {}) {}

  get(key: K): V | undefined {
    const value = this.map.get(key);
    if (value !== undefined) {                          // touch: move to the newest end
      this.map.delete(key);
      this.map.set(key, value);
    }
    return value;
  }

  set(key: K, value: V): void {
    if (this.map.has(key)) this.map.delete(key);
    this.map.set(key, value);
    while (this.map.size > this.limit) {
      const [oldKey, oldValue] = this.map.entries().next().value as [K, V];
      this.map.delete(oldKey);
      this.onEvict(oldValue, oldKey);
    }
  }

  delete(key: K): void {
    this.map.delete(key);
  }

  get size(): number {
    return this.map.size;
  }
}
