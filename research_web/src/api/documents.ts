// The PDF viewer's API (contract: research_app/docs/pdf_highlight_contract.md), typed from the generated schema.
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import type { components } from "./schema";

type S = components["schemas"];

/** A rectangle on a page: [x0, y0, x1, y1], each 0..1 of the page's width/height, origin at the TOP-LEFT. */
export type NormRect = [number, number, number, number];

export type LocateMethod = S["PdfLocation"]["method"];

/** One part of the quote's placement: a page (1-based) and the line boxes that cover the words. */
export type LocateMatch = { page: number; rects: NormRect[]; score: number };

/** POST /locate's reply, tightened: `matches` always there, every rect exactly 4 numbers. */
export type LocateResult = { page_count: number; method: LocateMethod; matches: LocateMatch[] };

/** Which stored PDF belongs to a paper (for "View PDF" in the paper panel, when the report doesn't say). */
export type PaperDocument = S["PaperDocument"];

/** The generated type is loose (`rects: number[][]`, `matches?`): drop what can't be drawn rather than crash. */
export function toLocateResult(raw: S["PdfLocation"]): LocateResult {
  const matches = (raw.matches ?? []).map((m) => ({
    page: m.page,
    score: m.score,
    rects: m.rects.filter((r): r is NormRect => r.length === 4 && r.every((n) => Number.isFinite(n))),
  })).filter((m) => Number.isInteger(m.page) && m.page >= 1);
  return { page_count: raw.page_count, method: raw.method, matches };
}

export const pdfUrl = (documentId: number) => `/api/documents/${documentId}/pdf`;

export async function locate(documentId: number, quote: string, passage?: string | null,
                             signal?: AbortSignal): Promise<LocateResult> {
  // the contract caps them (quote 1-2000 chars, passage 20000): a longer one would be a 422
  const body: S["LocateRequest"] = { quote: quote.slice(0, 2000), ...(passage ? { passage: passage.slice(0, 20_000) } : {}) };
  const raw = await api<S["PdfLocation"]>(`/api/documents/${documentId}/locate`, {
    method: "POST", body: JSON.stringify(body), signal,
  });
  return toLocateResult(raw);
}

/** Where a quote sits in a PDF. Cached for the session: the same citation opens instantly the second time. */
export function useLocate(documentId: number | null | undefined, quote: string | null | undefined,
                          passage?: string | null) {
  return useQuery({
    queryKey: ["locate", documentId, quote, passage ?? null],
    queryFn: ({ signal }) => locate(documentId as number, quote as string, passage, signal),
    enabled: typeof documentId === "number" && !!quote,
    staleTime: Infinity,
    gcTime: 30 * 60_000,
  });
}

/** The stored PDF of a paper (null id: none). `enabled` false skips the request (the citation already says). */
export function usePaperDocument(paperId: number | null | undefined, topicId: number, enabled = true) {
  return useQuery({
    queryKey: ["paper-document", topicId, paperId],
    queryFn: () => api<PaperDocument>(`/api/papers/${paperId}/document?topic_id=${topicId}`),
    enabled: enabled && typeof paperId === "number",
    staleTime: 5 * 60_000,
  });
}

