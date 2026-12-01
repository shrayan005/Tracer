import { describe, expect, it, vi } from "vitest";
import type { PDFDocumentProxy } from "pdfjs-dist";

// pdf.js never loads in tests: a stand-in with the one shared object activatePdf touches
const mapper = vi.hoisted(() => ({ pagesNumber: 0 }));
vi.mock("pdfjs-dist", () => ({
  getDocument: vi.fn(),
  GlobalWorkerOptions: {},
  VerbosityLevel: { ERRORS: 0 },
  PagesMapper: { instance: mapper },
}));
vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({ default: "/worker.mjs" }));

const { activatePdf, pdfErrorMessage } = await import("./pdfDocuments");
const doc = (numPages: number) => ({ numPages }) as PDFDocumentProxy;

describe("activatePdf", () => {
  it("sets the shared page count to the document being shown", () => {
    mapper.pagesNumber = 0;
    activatePdf(doc(25));
    expect(mapper.pagesNumber).toBe(25);
  });

  it("switching back to a longer PDF after a shorter one raises the count again", () => {
    activatePdf(doc(25));
    activatePdf(doc(8));          // a shorter PDF opened last: pdf.js would now refuse page 9+ of the long one
    expect(mapper.pagesNumber).toBe(8);
    activatePdf(doc(25));
    expect(mapper.pagesNumber).toBe(25);
  });
});

describe("pdfErrorMessage", () => {
  it("names a lost session and a missing file", () => {
    expect(pdfErrorMessage({ status: 401 })).toMatch(/Log in again/);
    expect(pdfErrorMessage({ status: 404 })).toMatch(/isn't available/);
    expect(pdfErrorMessage(new Error("network"))).toMatch(/connection/);
  });
});
