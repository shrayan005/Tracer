import { describe, expect, it, vi } from "vitest";
import type { LocateMatch } from "../api/documents";
import {
  bestMatch, initialView, Lru, matchNote, NO_PDF_NOTE, openingPage, orderMatches, pdfAvailability, zoomStep,
} from "./pdfView";

const m = (page: number, score: number, y = 0.5): LocateMatch => ({ page, score, rects: [[0.1, y, 0.9, y + 0.02]] });

describe("choosing the match", () => {
  it("orders matches page by page, top to bottom", () => {
    const ordered = orderMatches([m(3, 0.9), m(1, 0.5, 0.8), m(1, 0.4, 0.1)]);
    expect(ordered.map((x) => [x.page, x.score])).toEqual([[1, 0.4], [1, 0.5], [3, 0.9]]);
  });

  it("opens on the best score", () => {
    expect(bestMatch(orderMatches([m(2, 0.7), m(5, 0.95), m(9, 0.6)]))).toBe(1);
  });

  it("breaks a tie with the earlier match", () => {
    expect(bestMatch(orderMatches([m(6, 0.9), m(2, 0.9)]))).toBe(0);
  });

  it("prefers a match it can highlight; with none, its page; with nothing, -1", () => {
    const pageOnly: LocateMatch = { page: 4, score: 1, rects: [] };
    expect(bestMatch([pageOnly, m(7, 0.3)])).toBe(1);
    expect(bestMatch([pageOnly])).toBe(0);
    expect(bestMatch([])).toBe(-1);
  });

  it("drops impossible pages and opens on the chosen match's page", () => {
    const ordered = orderMatches([m(0, 1), m(4, 0.8)]);
    expect(ordered).toHaveLength(1);
    expect(openingPage({ page_count: 12, method: "exact", matches: ordered }, ordered, 0)).toBe(4);
    expect(openingPage(undefined, [], -1)).toBe(1);
  });
});

describe("what the viewer says about the match", () => {
  it("exact: nothing extra", () => {
    expect(matchNote("exact")).toEqual({ text: null, tone: "plain", offerText: false });
  });
  it("fuzzy: closest match", () => {
    expect(matchNote("fuzzy").text).toBe("Closest match");
  });
  it("passage: the surrounding passage", () => {
    expect(matchNote("passage").text).toBe("Showing the surrounding passage");
  });
  it("none: says so and offers the text view", () => {
    expect(matchNote("none")).toEqual({ text: "Couldn't place this quote in the PDF", tone: "warn", offerText: true });
  });
  it("not looked up yet: nothing", () => {
    expect(matchNote(undefined).text).toBeNull();
  });
});

describe("falling back to the text", () => {
  it("pdf=false opens the text, with a note", () => {
    const a = pdfAvailability(12, false);
    expect(a).toEqual({ state: "missing" });
    expect(initialView(a)).toEqual({ mode: "text", note: NO_PDF_NOTE });
  });

  it("no document opens the text too", () => {
    expect(initialView(pdfAvailability(null, false)).mode).toBe("text");
    expect(initialView(pdfAvailability(null, true)).mode).toBe("text");
  });

  it("a PDF opens the PDF, whatever the match method", () => {
    const a = pdfAvailability(12, true);
    expect(a).toEqual({ state: "available", documentId: 12 });
    expect(initialView(a)).toEqual({ mode: "pdf", note: null });
  });

  it("a document without a PDF (full text from XML) opens the text", () => {
    expect(pdfAvailability(12, false)).toEqual({ state: "missing" });
  });

  it("a citation without the fields is unknown: ask the paper's document", () => {
    expect(pdfAvailability(undefined, undefined)).toEqual({ state: "unknown" });
    expect(pdfAvailability(12, undefined)).toEqual({ state: "unknown" });
  });
});

describe("zoom", () => {
  it("steps around fit-width and stops at the ends", () => {
    expect(zoomStep(1, 1)).toBe(1.25);
    expect(zoomStep(1, -1)).toBe(0.8);
    expect(zoomStep(3, 1)).toBe(3);
    expect(zoomStep(0.5, -1)).toBe(0.5);
  });
});

describe("Lru", () => {
  it("keeps the most recently used and frees what drops out", () => {
    const evicted = vi.fn();
    const lru = new Lru<number, string>(2, evicted);
    lru.set(1, "a");
    lru.set(2, "b");
    lru.get(1);                 // 1 is now the newest
    lru.set(3, "c");            // so 2 goes
    expect(evicted).toHaveBeenCalledWith("b", 2);
    expect(lru.get(1)).toBe("a");
    expect(lru.get(2)).toBeUndefined();
    expect(lru.size).toBe(2);
  });
});
