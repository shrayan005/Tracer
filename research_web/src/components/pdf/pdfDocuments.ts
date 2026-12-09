// pdf.js, loaded ONLY by the lazy PDF viewer chunk (PdfPages.tsx): nothing in the main bundle imports this file.
// The worker is set up the standard Vite way: `?url` gives the hashed URL of pdf.js's own worker file.
import { getDocument, GlobalWorkerOptions, PagesMapper, VerbosityLevel, type PDFDocumentProxy } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { pdfUrl } from "../../api/documents";
import { Lru } from "../../lib/pdfView";

// "?v=2": until 9 Dec 2026 the Docker nginx sent this .mjs as application/octet-stream with "immutable, 1 year";
// browsers that cached that copy would keep refusing it. A new URL makes them fetch it again (nginx ignores ?v).
GlobalWorkerOptions.workerSrc = `${workerUrl}?v=2`;

// The last few PDFs opened this session stay loaded: clicking between citations of the same few papers is
// instant. A document that drops out is destroyed (frees its worker memory).
const documents = new Lru<number, Promise<PDFDocumentProxy>>(4, (loading) => {
  loading.then((doc) => doc.destroy()).catch(() => {});
});

export function loadPdf(documentId: number): Promise<PDFDocumentProxy> {
  const cached = documents.get(documentId);
  if (cached) return cached;
  const loading = getDocument({
    url: pdfUrl(documentId),           // same origin: the login cookie goes along
    isEvalSupported: false,            // no eval() for fonts, ever
    enableXfa: false,
    verbosity: VerbosityLevel.ERRORS,  // not "TT: undefined function" font warnings for every paper
  }).promise;
  loading.catch(() => documents.delete(documentId));   // a failure isn't cached: Retry loads it again
  documents.set(documentId, loading);
  return loading;
}

/** Make `doc` the document pdf.js pages are asked of. pdf.js 5 keeps the page count in ONE object shared by every
 *  open document (PagesMapper, for its page-reordering editor) and refuses `getPage(n)` above the count of the
 *  document loaded LAST: with several PDFs kept open, going back to a longer one failed with "Invalid page
 *  request" and the viewer stayed on its skeleton. We never reorder pages, so resetting the count is all it takes.
 *  Call it before asking `doc` for pages (one viewer shows one document at a time). */
export function activatePdf(doc: PDFDocumentProxy): void {
  const mapper = (PagesMapper as { instance?: { pagesNumber: number } } | undefined)?.instance;
  if (mapper && mapper.pagesNumber !== doc.numPages) mapper.pagesNumber = doc.numPages;
}

/** A pdf.js failure in words a reader understands. */
export function pdfErrorMessage(error: unknown): string {
  const e = error as { name?: string; status?: number; message?: string } | null;
  if (e?.status === 401) return "Your session has ended. Log in again to see this PDF.";
  if (e?.status === 403 || e?.status === 404) return "This PDF isn't available any more.";
  if (e?.status && e.status >= 500) return "The server couldn't send this PDF. Try again in a moment.";
  if (e?.name === "InvalidPDFException") return "This file isn't a readable PDF.";
  if (e?.name === "PasswordException") return "This PDF is password-protected.";
  return "The PDF couldn't be loaded. Check your connection and try again.";
}
