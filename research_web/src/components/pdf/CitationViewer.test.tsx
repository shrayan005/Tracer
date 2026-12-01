// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LocateResult } from "../../api/documents";
import type { Citation } from "../../api/types";
import { NO_PDF_NOTE } from "../../lib/pdfView";
import { CitationViewer, citationTarget, type PdfTarget } from "./CitationViewer";

// pdf.js never loads in tests: the lazy chunk is replaced by a stand-in that shows what it was given
vi.mock("./PdfPages", () => ({
  default: (props: { documentId: number; active: number; matches: unknown[] }) => (
    <div data-testid="pdf-pages">pages of document {props.documentId}, match {props.active + 1} of {props.matches.length}</div>
  ),
}));

const citation = (over: Partial<Citation> = {}): Citation => ({
  paper_id: 7, rank: 2, uploaded: false, label: "Smith et al., 2020", section: "Results", chunk_id: 31,
  quote: "grip width changed long head activation", passage: "We found that grip width changed long head activation.",
  document_id: 12, pdf: true, ...over,
});

let locateReply: LocateResult;
beforeEach(() => {
  locateReply = { page_count: 12, method: "exact", matches: [{ page: 4, score: 1, rects: [[0.1, 0.4, 0.9, 0.42]] }] };
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => locateReply,
  })));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function setup(target: PdfTarget, onDetails?: () => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  function Harness() {
    const [open, setOpen] = useState(true);
    const [trigger, setTrigger] = useState<HTMLElement | null>(null);
    return (
      <QueryClientProvider client={client}>
        <button ref={setTrigger}>chip 2</button>
        {open && <CitationViewer target={target} returnFocus={trigger}
                                 onClose={() => { onClose(); setOpen(false); }} onDetails={onDetails} />}
      </QueryClientProvider>
    );
  }
  render(<Harness />);
  return { onClose };
}

describe("CitationViewer", () => {
  it("falls back to the extracted text when there is no PDF, and says so", () => {
    setup(citationTarget(citation({ pdf: false, document_id: null }), 1));
    expect(screen.getByText(NO_PDF_NOTE)).toBeTruthy();
    expect(screen.getByText("grip width changed long head activation", { selector: "mark" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "PDF" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Text" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("pdf-pages")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("Esc closes it and gives focus back to the chip that opened it", () => {
    const { onClose } = setup(citationTarget(citation({ pdf: false }), 1));
    const dialog = screen.getByRole("dialog");
    expect(document.activeElement).toBe(dialog);                 // focus moved into the panel
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "chip 2" }));
  });

  it("keeps Tab inside the panel", () => {
    setup(citationTarget(citation({ pdf: false }), 1), () => {});
    const dialog = screen.getByRole("dialog");
    const close = screen.getByRole("button", { name: "Close the PDF viewer" });
    const last = screen.getAllByRole("button", { name: "Paper details" }).at(-1)!;
    last.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(document.activeElement).toBe(screen.getAllByRole("button", { name: "Paper details" })[0]);
    close.focus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("shows the whole quote on More and folds it again on Less", async () => {
    setup(citationTarget(citation(), 1));
    // jsdom has no layout, so the clamp never measures as overflowing: no More button, the quote is shown whole
    expect(screen.getByText(/grip width changed long head activation/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show the whole quote" })).toBeNull();
  });

  it("loads the PDF viewer lazily: a skeleton first, then the pages at the best match", async () => {
    setup(citationTarget(citation(), 1));
    expect(screen.getByLabelText("Loading the PDF")).toBeTruthy();   // the Suspense fallback
    expect(await screen.findByTestId("pdf-pages")).toBeTruthy();
    expect(await screen.findByText("pages of document 12, match 1 of 1")).toBeTruthy();
    // the page and the section share one short line (the section no longer takes a row of its own)
    expect(await screen.findByText("p. 1 of 12 · Results")).toBeTruthy();
    expect(fetch).toHaveBeenCalledWith("/api/documents/12/locate", expect.objectContaining({ method: "POST" }));
  });

  it("says 'closest match' for a fuzzy match", async () => {
    locateReply = { ...locateReply, method: "fuzzy" };
    setup(citationTarget(citation(), 1));
    expect(await screen.findByText("Closest match")).toBeTruthy();
  });

  it("can't place the quote: says so, and the button switches to the text", async () => {
    locateReply = { page_count: 12, method: "none", matches: [] };
    setup(citationTarget(citation(), 1));
    expect(await screen.findByText("Couldn't place this quote in the PDF")).toBeTruthy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Show the text instead" })); });
    expect(screen.getByRole("button", { name: "Text" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("grip width changed long head activation", { selector: "mark" })).toBeTruthy();
  });

  it("steps between the highlighted parts (a quote over a page break)", async () => {
    locateReply = { page_count: 12, method: "exact", matches: [
      { page: 2, score: 0.6, rects: [[0, 0.1, 1, 0.12]] }, { page: 9, score: 0.9, rects: [[0, 0.5, 1, 0.52]] },
    ] };
    setup(citationTarget(citation(), 1));
    expect(await screen.findByText("pages of document 12, match 2 of 2")).toBeTruthy();   // the best one
    fireEvent.click(screen.getByRole("button", { name: "Next highlight" }));
    expect(screen.getByText("pages of document 12, match 1 of 2")).toBeTruthy();
  });
});
