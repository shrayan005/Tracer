import {
  ChevronDown, ChevronUp, Download, ExternalLink, FileText, Info, Loader2, Minus, Plus, RotateCw, X,
} from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { pdfUrl, useLocate, usePaperDocument } from "../../api/documents";
import type { Citation } from "../../api/types";
import {
  bestMatch, initialView, matchNote, NO_PDF_NOTE, orderMatches, pdfAvailability, zoomStep, type PdfAvailability,
  type ViewMode,
} from "../../lib/pdfView";
import { QuotedPassage } from "../PaperPanel";
import { LazyPdfPages } from "./LazyPdfPages";
import { PdfSkeleton } from "./PdfStates";

/** What the viewer shows: a citation (its quote is found and highlighted), or a whole paper ("View PDF"). */
export type PdfTarget = {
  key: string;                    // changes when another citation is opened (the panel stays, its content swaps)
  topicId: number;
  paperId: number;
  label: string;                  // "Smith et al., 2020"
  title?: string | null;
  citation?: Citation | null;     // null: the whole paper, nothing to highlight
  documentId?: number | null;     // undefined: not known yet (ask the paper's document endpoint)
  pdf?: boolean;
};

/** A citation (or a paper's "View PDF") as a viewer target. */
export function citationTarget(citation: Citation, topicId: number, title?: string | null): PdfTarget {
  return {
    key: `c:${citation.chunk_id}:${citation.quote}`, topicId, paperId: citation.paper_id, label: citation.label, title,
    citation, documentId: citation.document_id, pdf: citation.pdf,
  };
}

type Props = {
  target: PdfTarget;
  onClose: () => void;
  onDetails?: () => void;          // "Paper details": the paper panel (the text view of before)
  returnFocus?: HTMLElement | null;   // the chip that opened the viewer: focus goes back to it on close
};

/** The citation viewer: the real PDF with the quoted passage highlighted, in the right-hand panel (a full-screen
 *  sheet on phones). Esc closes it and focus goes back to the chip that opened it; Tab stays inside it. */
export function CitationViewer({ target, onClose, onDetails, returnFocus }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const narrow = useMediaQuery("(max-width: 768px)");

  // focus moves into the panel when it opens AND when another citation swaps in (the click left it on the chip)
  useEffect(() => { root.current?.focus({ preventScroll: true }); }, [target.key]);
  // the panel opening beside the page narrows it: the text reflows and the clicked chip can slide out of view.
  // Bring it back (after the reflow), so the claim and its source are seen side by side.
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const chip = returnFocus;
      if (!chip?.isConnected || chip.closest(".pdf-viewer")) return;
      const box = chip.getBoundingClientRect();
      const area = chip.closest(".main-body")?.getBoundingClientRect() ?? { top: 0, bottom: window.innerHeight };
      if (box.top < area.top || box.bottom > area.bottom) chip.scrollIntoView?.({ block: "center" });
    });
    return () => cancelAnimationFrame(frame);
  }, [target.key, returnFocus]);

  const close = useCallback(() => {
    const back = returnFocus;
    onClose();
    if (back?.isConnected) back.focus();
    // "View PDF" was inside the paper panel this viewer replaced: that panel comes back as NEW elements a moment
    // later (the old button was still connected just now, then removed with focus on it). Once React has swapped
    // the panel, focus the new button if focus was lost to <body>. The swap takes a render or two (more on a busy
    // page): watch for up to ~half a second rather than a fixed two frames, which lost focus about 1 time in 3.
    let frames = 0;
    const settle = () => {
      const now = document.activeElement;
      const lost = !now || now === document.body || !now.isConnected;
      if (lost) {
        const next = document.querySelector<HTMLElement>("[data-pdf-return]");
        if (next) { next.focus(); return; }
      } else if (now !== back && !now.closest(".pdf-viewer")) {
        return;                                   // focus is somewhere real (the chip, or the reader moved on)
      }
      if (++frames < 30) requestAnimationFrame(settle);
    };
    requestAnimationFrame(settle);
  }, [onClose, returnFocus]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      close();
    } else if (e.key === "Tab") {
      trapTab(e, root.current);
    } else if (scroller.current && e.target !== scroller.current && !e.altKey && !e.ctrlKey && !e.metaKey) {
      scrollByKey(e, scroller.current);
    }
  };

  const titleId = useId();
  return (
    <div className="pdf-viewer" ref={root} tabIndex={-1} role="dialog" aria-modal={narrow} aria-labelledby={titleId}
         onKeyDown={onKeyDown}>
      <ViewerContent target={target} close={close} onDetails={onDetails} scroller={scroller} titleId={titleId} />
    </div>
  );
}

function ViewerContent({ target, close, onDetails, scroller, titleId }: {
  target: PdfTarget; close: () => void; onDetails?: () => void; scroller: React.RefObject<HTMLDivElement>;
  titleId: string;
}) {
  const citation = target.citation ?? null;
  const known = pdfAvailability(target.documentId, target.pdf);
  const lookup = usePaperDocument(target.paperId, target.topicId, known.state === "unknown");
  const availability: PdfAvailability = known.state !== "unknown" ? known
    : lookup.data ? pdfAvailability(lookup.data.document_id, lookup.data.pdf)
    : lookup.isError ? { state: "missing" } : { state: "unknown" };
  const documentId = availability.state === "available" ? availability.documentId : null;

  // per citation: the chosen view and match reset when another citation swaps in (zoom stays: it's the reader's)
  const [shown, setShown] = useState(target.key);
  const [chosenMode, setChosenMode] = useState<ViewMode | null>(null);
  const [chosenMatch, setChosenMatch] = useState<number | null>(null);
  const [quoteOpen, setQuoteOpen] = useState(false);
  if (shown !== target.key) {
    setShown(target.key);
    setChosenMode(null);
    setChosenMatch(null);
    setQuoteOpen(false);
  }
  const [zoom, setZoom] = useState(1);
  const [pages, setPages] = useState<{ documentId: number; count: number } | null>(null);
  const [page, setPage] = useState(1);

  const locate = useLocate(documentId, citation?.quote, citation?.passage || null);
  const ordered = useMemo(() => orderMatches(locate.data?.matches ?? []), [locate.data]);
  const active = chosenMatch ?? bestMatch(ordered);
  const located = !documentId || !citation || locate.isSuccess || locate.isError;
  const note = matchNote(locate.data?.method);
  const opening = initialView(availability);
  const mode: ViewMode = availability.state === "missing" ? "text" : chosenMode ?? opening.mode;
  const pageCount = pages && pages.documentId === documentId ? pages.count : locate.data?.page_count ?? null;

  const step = (direction: 1 | -1) =>
    setChosenMatch((ordered.length + active + direction) % ordered.length);

  const zoomBy = (direction: 1 | -1) => setZoom((z) => zoomStep(z, direction));
  const onZoomKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (mode !== "pdf" || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomBy(1); }
    else if (e.key === "-") { e.preventDefault(); zoomBy(-1); }
    else if (e.key === "0") { e.preventDefault(); setZoom(1); }
  };

  const fileName = `${target.label.replace(/[^\w.,\- ]+/g, "").trim() || "paper"}.pdf`;
  const pageText = mode === "pdf" && documentId !== null && pageCount ? `p. ${Math.min(page, pageCount)} of ${pageCount}` : null;
  const section = citation?.section?.trim() || null;
  const textButton = citation && (
    <button type="button" className="btn-outline" onClick={() => setChosenMode("text")}><FileText size={14} /> Show the text</button>
  );

  return (
    <div className="pdf-shell" onKeyDown={onZoomKey}>
      <header className="pdf-head">
        <div className="pdf-head-row">
          <span className="pill pill-brand pdf-label" title={target.label}>{target.label}</span>
          <span className="spacer" />
          {onDetails && (
            <button type="button" className="icon-button" onClick={onDetails} title="Paper details" aria-label="Paper details">
              <Info size={16} />
            </button>
          )}
          {documentId !== null && (
            <>
              <a className="icon-button" href={`${pdfUrl(documentId)}#page=${page}`} target="_blank" rel="noreferrer"
                 title="Open in a new tab" aria-label="Open the PDF in a new tab"><ExternalLink size={16} /></a>
              <a className="icon-button" href={`${pdfUrl(documentId)}?download=1`} download={fileName} title="Download" aria-label="Download the PDF">
                <Download size={16} />
              </a>
            </>
          )}
          <button type="button" className="icon-button" onClick={close} title="Close (Esc)" aria-label="Close the PDF viewer">
            <X size={16} />
          </button>
        </div>
        <h2 id={titleId} className="pdf-title">{target.title || target.label}</h2>
        {citation && (
          <Quote text={citation.quote} open={quoteOpen} onToggle={() => setQuoteOpen((o) => !o)} />
        )}
        {mode === "pdf" && citation && documentId !== null && (
          <MatchLine locating={!located} error={locate.error} onRetry={() => locate.refetch()} note={note}
                     onText={() => setChosenMode("text")} />
        )}
        <div className="pdf-toolbar">
          {citation && (     /* a whole paper ("View PDF") has no passage to show as text: no toggle */
            <div className="segmented" role="group" aria-label="View">
              <button type="button" className={mode === "pdf" ? "seg active" : "seg"} aria-pressed={mode === "pdf"}
                      disabled={availability.state !== "available"} onClick={() => setChosenMode("pdf")}
                      title={availability.state === "missing" ? "No PDF available for this paper" : undefined}>PDF</button>
              <button type="button" className={mode === "text" ? "seg active" : "seg"} aria-pressed={mode === "text"}
                      onClick={() => setChosenMode("text")}>Text</button>
            </div>
          )}
          {/* where we are, in one short line: "p. 13 of 25 · Discussion" (the section used to take a row of its own) */}
          {(pageText || section) && (
            <span className="pdf-meta muted small" aria-live="polite">{[pageText, section].filter(Boolean).join(" · ")}</span>
          )}
          <span className="spacer" />
          {mode === "pdf" && ordered.length > 1 && (
            <div className="pdf-tool-group" role="group" aria-label="Highlights">
              <button type="button" className="icon-button" onClick={() => step(-1)} aria-label="Previous highlight"
                      title="Previous highlight">
                <ChevronUp size={16} />
              </button>
              <span className="pdf-tool-text" aria-live="polite">{active + 1} of {ordered.length}</span>
              <button type="button" className="icon-button" onClick={() => step(1)} aria-label="Next highlight"
                      title="Next highlight (a quote over a page break is highlighted on both pages)">
                <ChevronDown size={16} />
              </button>
            </div>
          )}
          {mode === "pdf" && documentId !== null && (
            <div className="pdf-tool-group" role="group" aria-label="Zoom">
              <button type="button" className="icon-button" onClick={() => zoomBy(-1)} aria-label="Zoom out" title="Zoom out (−)"
                      disabled={zoom <= 0.5}><Minus size={15} /></button>
              <button type="button" className="pdf-tool-text pdf-zoom" onClick={() => setZoom(1)}
                      title="Fit to width (0)" aria-label={zoom === 1 ? "Fit to width" : `Zoom ${Math.round(zoom * 100)}%, fit to width`}>
                {zoom === 1 ? "Fit" : `${Math.round(zoom * 100)}%`}
              </button>
              <button type="button" className="icon-button" onClick={() => zoomBy(1)} aria-label="Zoom in" title="Zoom in (+)"
                      disabled={zoom >= 3}><Plus size={15} /></button>
            </div>
          )}
        </div>
      </header>

      <div className="pdf-body">
        {availability.state === "unknown" && <PdfSkeleton />}
        {mode === "pdf" && documentId !== null && (
          <LazyPdfPages documentId={documentId} zoom={zoom} matches={ordered} active={active}
                        focusKey={`${target.key}#${active}`} ready={located} scrollerRef={scroller}
                        onDocument={setPages} onPage={setPage} label={`PDF of ${target.label}`}
                        fallbackAction={textButton} />
        )}
        {mode === "text" && availability.state !== "unknown" && (
          <TextView citation={citation} missing={availability.state === "missing"} onDetails={onDetails} />
        )}
      </div>
    </div>
  );
}

/** The quote, clamped (two lines; one on phones) until "More". A tap anywhere on a clamped quote opens it (a
 *  bigger target than the small button on a phone); "Less" closes it, so text in the open quote can be selected. */
function Quote({ text, open, onToggle }: { text: string; open: boolean; onToggle: () => void }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [long, setLong] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => setLong(el.scrollHeight > el.clientHeight + 1);
    measure();
    // the clamp changes with the width (1 line on phones, 2 beside the page): measure again when it does
    if (typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text, open]);
  const expandable = long || open;
  // the clamp is on the inner span: on the padded blockquote itself the next line showed through the bottom
  // padding, cut in half
  return (
    <blockquote className={`pdf-quote${open ? " open" : ""}${expandable && !open ? " is-clamped" : ""}`}
                onClick={expandable && !open ? onToggle : undefined}>
      <span ref={ref} className="pdf-quote-text">“{text}”</span>
      {expandable && (
        <button type="button" className="pdf-quote-more" aria-expanded={open} aria-label={open ? "Show less of the quote" : "Show the whole quote"}
                onClick={(e) => { e.stopPropagation(); onToggle(); }}>
          {open ? "Less" : "More"}
        </button>
      )}
    </blockquote>
  );
}

/** How well the quote was placed, in plain words (nothing for an exact match). */
function MatchLine({ locating, error, onRetry, note, onText }: {
  locating: boolean; error: Error | null; onRetry: () => void; note: ReturnType<typeof matchNote>; onText: () => void;
}) {
  if (locating) return <p className="pdf-note muted" role="status"><Loader2 size={13} className="spin" /> Finding the passage…</p>;
  if (error) {
    // a 404 is the PDF itself being gone: the page area already says so (with its own Try again)
    if ((error as { status?: number }).status === 404) return null;
    return (
      <p className="pdf-note pdf-note-warn" role="status">
        Couldn't look up where the passage is.
        <button type="button" className="link-button pdf-note-action" onClick={onRetry}><RotateCw size={12} /> Try again</button>
      </p>
    );
  }
  if (!note.text) return null;
  return (
    <p className={note.tone === "warn" ? "pdf-note pdf-note-warn" : "pdf-note"} role="status">
      {note.text}
      {note.offerText && <button type="button" className="link-button pdf-note-action" onClick={onText}>Show the text instead</button>}
    </p>
  );
}

/** The extracted text: the cited passage with the quote marked (what the panel showed before), or a note. */
function TextView({ citation, missing, onDetails }: { citation: Citation | null; missing: boolean; onDetails?: () => void }) {
  return (
    <div className="pdf-text-view">
      {missing && (
        <p className="notice notice-info pdf-missing">
          <Info size={15} /> <span>{citation ? NO_PDF_NOTE : "No PDF available for this paper."}</span>
        </p>
      )}
      {citation && <QuotedPassage citation={citation} />}
      {onDetails && (
        <button type="button" className="btn-outline" onClick={onDetails}><Info size={14} /> Paper details</button>
      )}
    </div>
  );
}

/** Tab and Shift+Tab cycle inside the panel. */
function trapTab(e: KeyboardEvent<HTMLElement>, container: HTMLElement | null) {
  if (!container) return;
  const items = [...container.querySelectorAll<HTMLElement>(
    'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )].filter((el) => !el.closest("[hidden]"));
  if (!items.length) { e.preventDefault(); return; }
  const first = items[0], last = items[items.length - 1];
  const current = document.activeElement;
  if (e.shiftKey && (current === first || current === container)) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && current === last) { e.preventDefault(); first.focus(); }
}

/** Arrows, PageUp/PageDown, Home/End scroll the pages wherever focus is in the panel (the page column itself
 *  scrolls natively when focused). */
function scrollByKey(e: KeyboardEvent<HTMLElement>, scroller: HTMLElement) {
  const tag = (e.target as HTMLElement).tagName;
  if (tag === "INPUT" || tag === "TEXTAREA") return;
  const page = scroller.clientHeight * 0.9;
  const moves: Record<string, { top?: number; left?: number }> = {
    ArrowDown: { top: 48 }, ArrowUp: { top: -48 }, ArrowRight: { left: 48 }, ArrowLeft: { left: -48 },
    PageDown: { top: page }, PageUp: { top: -page }, " ": { top: e.shiftKey ? -page : page },
  };
  if (e.key === " " && tag === "BUTTON") return;          // Space presses a button
  if (e.key === "Home") { e.preventDefault(); scroller.scrollTo({ top: 0 }); return; }
  if (e.key === "End") { e.preventDefault(); scroller.scrollTo({ top: scroller.scrollHeight }); return; }
  const move = moves[e.key];
  if (!move) return;
  e.preventDefault();
  scroller.scrollBy(move);
}

function useMediaQuery(query: string): boolean {
  const get = () => typeof window.matchMedia === "function" && window.matchMedia(query).matches;
  const [matches, setMatches] = useState(get);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const list = window.matchMedia(query);
    const update = () => setMatches(list.matches);
    list.addEventListener("change", update);
    return () => list.removeEventListener("change", update);
  }, [query]);
  return matches;
}
