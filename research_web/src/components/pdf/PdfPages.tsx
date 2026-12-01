// The PDF itself: pages stacked in a scrolling column, drawn only near the view (a 40-page PDF draws 2 or 3
// pages, not 40), each with a selectable text layer and the citation's highlights on top.
// Loaded lazily (React.lazy in CitationViewer): pdf.js is not in the main bundle.
import { useQuery } from "@tanstack/react-query";
import { TextLayer, type PDFDocumentProxy, type RenderTask } from "pdfjs-dist";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import type { LocateMatch } from "../../api/documents";
import {
  centreOn, movePoint, pageTops, rectToPercentStyle, rectToPixels, unionBox, visiblePages, type ColumnLayout,
} from "../../lib/pdfGeometry";
import { activatePdf, loadPdf, pdfErrorMessage } from "./pdfDocuments";
import { PdfError, PdfSkeleton } from "./PdfStates";

const GAP = 12;          // between pages (px)
const PAD = 16;          // around the column
const MAX_CANVAS_PIXELS = 16_777_216;    // iOS refuses bigger canvases

type PageSize = { width: number; height: number; rotation: number };   // at scale 1, already turned

/** How the backend's rects relate to the drawn page. The contract (pdf_highlight_contract.md, section 3) says
 *  "of the page as displayed (page rotation applied)": pdf.js draws the page turned the same way, so no further
 *  turn. If a backend ever sends unrotated coordinates, return the page's own rotation here instead. */
const rectRotation = (_page: PageSize) => 0;

export type PdfPagesProps = {
  documentId: number;
  zoom: number;                  // 1 = fit the panel's width
  matches: LocateMatch[];        // in reading order
  active: number;                // index into matches, -1 for none
  focusKey: string;              // when it changes (and `ready`), scroll to the active match (or the top)
  ready: boolean;                // false while the match is still being looked up: don't jump twice
  scrollerRef: RefObject<HTMLDivElement>;
  onDocument: (info: { documentId: number; count: number }) => void;   // pass a stable function
  onPage: (page: number) => void;
  label: string;                 // for screen readers: "PDF of Smith et al., 2020"
  fallbackAction?: ReactNode;    // another way on when the PDF fails (e.g. "Show the text")
};

export default function PdfPages(props: PdfPagesProps) {
  const { documentId } = props;
  const doc = useQuery({
    queryKey: ["pdf-document", documentId],
    queryFn: () => loadPdf(documentId),
    staleTime: Infinity,
    gcTime: 0,                    // the LRU in pdfDocuments keeps the documents: no second copy here
    structuralSharing: false,     // a live pdf.js object, not JSON
    retry: false,
  });
  if (doc.isPending) return <PdfSkeleton />;
  if (doc.error) {
    return <PdfError message={pdfErrorMessage(doc.error)} onRetry={() => doc.refetch()}>{props.fallbackAction}</PdfError>;
  }
  return <Pages key={documentId} doc={doc.data} {...props} />;
}

function Pages({ doc, documentId, zoom, matches, active, focusKey, ready, scrollerRef, onDocument, onPage, label,
                 fallbackAction }: PdfPagesProps & { doc: PDFDocumentProxy }) {
  const [sizes, setSizes] = useState<PageSize[] | null>(null);
  const [sizeError, setSizeError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [view, setView] = useState({ width: 0, height: 0, scrollTop: 0 });

  // every page's size up front (cheap: no drawing), so the column has its real height and a match on
  // page 30 can be scrolled to before pages 1-29 are ever drawn
  useEffect(() => {
    let cancelled = false;
    activatePdf(doc);                 // another PDF opened since: pdf.js would refuse this one's later pages
    const all = Array.from({ length: doc.numPages }, (_, i) => doc.getPage(i + 1).then((page) => {
      const v = page.getViewport({ scale: 1 });
      return { width: v.width, height: v.height, rotation: v.rotation };
    }));
    Promise.all(all).then((s) => { if (!cancelled) setSizes(s); }).catch(() => {
      if (!cancelled) { setSizes(null); setSizeError(true); }       // never a skeleton forever
    });
    onDocument({ documentId, count: doc.numPages });
    return () => { cancelled = true; };
  }, [doc, documentId, onDocument, attempt]);

  // follow the panel's size and the scroll position (one update per frame)
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    let frame = 0;
    const measure = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => setView({
        width: scroller.clientWidth, height: scroller.clientHeight, scrollTop: scroller.scrollTop,
      }));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(scroller);
    scroller.addEventListener("scroll", measure, { passive: true });
    return () => { observer.disconnect(); scroller.removeEventListener("scroll", measure); cancelAnimationFrame(frame); };
  }, [scrollerRef, sizes]);

  const widest = sizes ? Math.max(...sizes.map((s) => s.width)) : 0;
  const scale = view.width && widest ? Math.max(0.1, ((view.width - 2 * PAD) / widest) * zoom) : 0;
  const layout = useMemo(() => {
    if (!sizes || !scale) return null;
    const heights = sizes.map((s) => s.height * scale);
    const widths = sizes.map((s) => s.width * scale);
    const tops = pageTops(heights, GAP, PAD);
    const inner = Math.max(view.width, Math.max(...widths) + 2 * PAD);
    const lefts = widths.map((w) => Math.max(PAD, (inner - w) / 2));
    const total = (tops.at(-1) ?? 0) + (heights.at(-1) ?? 0) + PAD;
    return { heights, widths, tops, lefts, inner, total };
  }, [sizes, scale, view.width]);

  const range = layout ? visiblePages(layout.tops, layout.heights, view.scrollTop, view.height, 1)
                       : { first: 0, last: -1, current: 0 };
  const current = range.current;
  useEffect(() => { if (layout) onPage(current + 1); }, [current, layout, onPage]);

  // zooming (or the panel's width changing) keeps a spot where it is on screen: the start of the current highlight
  // when it's in view (one zooms in to read it: at 200% the old "middle of the view" pushed its first words off
  // the left edge), else the middle of the view
  const lastLayout = useRef<{ scale: number; layout: ColumnLayout } | null>(null);
  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    const before = lastLayout.current;
    if (layout) lastLayout.current = { scale, layout };
    if (!scroller || !layout || !sizes || !before || before.scale === scale) return;
    let x = scroller.scrollLeft + scroller.clientWidth / 2;
    let y = scroller.scrollTop + scroller.clientHeight / 2;
    const match = active >= 0 ? matches[active] : undefined;
    const i = match ? Math.min(match.page, sizes.length) - 1 : -1;
    const boxIn = (l: ColumnLayout) => (match && i >= 0 ? unionBox(match.rects.map((r) => rectToPixels(r, {
      width: l.widths[i], height: l.heights[i], rotation: rectRotation(sizes[i]),
    }))) : null);
    const box = boxIn(before.layout);
    let anchored = false;
    if (box) {
      const left = before.layout.lefts[i] + box.left, top = before.layout.tops[i] + box.top;
      const inView = top + box.height > scroller.scrollTop && top < scroller.scrollTop + scroller.clientHeight
        && left < scroller.scrollLeft + scroller.clientWidth && left + box.width > scroller.scrollLeft;
      if (inView) { x = Math.max(left - 8, scroller.scrollLeft); y = top; anchored = true; }
    }
    const onScreen = { x: x - scroller.scrollLeft, y: y - scroller.scrollTop };
    const moved = movePoint(x, y, before.layout, layout);
    let left = moved.x - onScreen.x, top = moved.y - onScreen.y;
    const after = anchored ? boxIn(layout) : null;
    if (after) {
      // the highlight grew: slide the view so it stays whole on screen (its start wins when it's wider than the view)
      const M = 8, w = scroller.clientWidth, h = scroller.clientHeight;
      const l = layout.lefts[i] + after.left, t = layout.tops[i] + after.top;
      left = Math.min(Math.max(left, l + after.width - w + M), l - M);
      top = Math.min(Math.max(top, t + after.height - h + M), t - M);
    }
    scroller.scrollLeft = left;
    scroller.scrollTop = top;
  }, [scale, layout, sizes, matches, active, scrollerRef]);

  // open on the match: jump the first time, glide between matches after that
  const focused = useRef<string | null>(null);
  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !layout || !sizes || !ready || focused.current === focusKey) return;
    const smooth = focused.current !== null && !prefersReducedMotion();
    focused.current = focusKey;
    const match = active >= 0 ? matches[active] : undefined;
    const i = match ? Math.min(match.page, sizes.length) - 1 : 0;
    const page = { width: layout.widths[i], height: layout.heights[i], rotation: rectRotation(sizes[i]) };
    const box = match ? unionBox(match.rects.map((r) => rectToPixels(r, page))) : null;
    const target = box
      ? centreOn(box, layout.tops[i], layout.lefts[i], { width: scroller.clientWidth, height: scroller.clientHeight })
      : { top: Math.max(0, layout.tops[i] - PAD), left: 0 };
    scroller.scrollTo({ ...target, behavior: smooth ? "smooth" : "auto" });
    setView((v) => ({ ...v, scrollTop: scroller.scrollTop }));
  }, [focusKey, ready, layout, sizes, matches, active, scrollerRef]);

  return (
    <div className="pdf-scroller" ref={scrollerRef} tabIndex={0} role="document" aria-label={label}>
      {sizeError && (
        <PdfError message="The pages of this PDF couldn't be read. Try again in a moment."
                  onRetry={() => { setSizeError(false); setAttempt((a) => a + 1); }}>{fallbackAction}</PdfError>
      )}
      {!layout && !sizeError && <PdfSkeleton inline />}
      {layout && sizes && (
        <div className="pdf-column" style={{ height: layout.total, width: layout.inner }}>
          {sizes.map((s, i) => {
            const own = matches.map((m, n) => ({ m, n })).filter(({ m }) => m.page === i + 1);
            return (
              <PageView key={i} doc={doc} index={i} count={sizes.length} rotation={rectRotation(s)} scale={scale}
                        draw={i >= range.first && i <= range.last}
                        style={{ top: layout.tops[i], left: layout.lefts[i], width: layout.widths[i], height: layout.heights[i] }}
                        highlights={own.map(({ m, n }) => ({ rects: m.rects, current: n === active }))}
                        pulseKey={focusKey} />
            );
          })}
        </div>
      )}
    </div>
  );
}

const prefersReducedMotion = () =>
  typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// every entry is part of the ONE placement of the quote (a quote over a page break gives two): all are marked
// the same; the one scrolled to pulses
type Highlight = { rects: LocateMatch["rects"]; current: boolean };

/** One page: a placeholder of the right size, drawn (canvas + text layer) only while near the view. A new
 *  drawing goes into a fresh canvas that replaces the old one when done: zooming never flashes white, and a
 *  cancelled drawing never fights over a canvas. Until a page is drawn it shimmers (CSS: an empty .pdf-canvas). */
function PageView({ doc, index, count, rotation, scale, draw, style, highlights, pulseKey }: {
  doc: PDFDocumentProxy; index: number; count: number; rotation: number; scale: number; draw: boolean;
  style: React.CSSProperties; highlights: Highlight[]; pulseKey: string;
}) {
  const canvasHost = useRef<HTMLDivElement>(null);
  const textHost = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const canvasBox = canvasHost.current;
    const textBox = textHost.current;
    if (!canvasBox || !textBox) return;
    if (!draw) {                                     // scrolled away: free the canvas memory
      canvasBox.replaceChildren();
      textBox.replaceChildren();
      return;
    }
    let cancelled = false;
    let task: RenderTask | null = null;
    let text: TextLayer | null = null;
    activatePdf(doc);
    doc.getPage(index + 1).then((page) => {
      if (cancelled) return;
      const viewport = page.getViewport({ scale });
      const ratio = Math.min(window.devicePixelRatio || 1, 2,
                             Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height)));
      const canvas = document.createElement("canvas");
      canvas.width = Math.floor(viewport.width * ratio);
      canvas.height = Math.floor(viewport.height * ratio);
      canvas.setAttribute("aria-hidden", "true");
      task = page.render({ canvas, viewport, transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined });
      task.promise.then(() => {
        if (cancelled) return;
        canvasBox.replaceChildren(canvas);
      }).catch(() => { /* cancelled (scrolled away, zoomed, another PDF): nothing to do */ });

      const layer = document.createElement("div");
      layer.className = "textLayer";
      text = new TextLayer({ textContentSource: page.streamTextContent(), container: layer, viewport });
      text.render().then(() => { if (!cancelled) textBox.replaceChildren(layer); }).catch(() => {});
    }).catch(() => {});
    return () => { cancelled = true; task?.cancel(); text?.cancel(); };
  }, [doc, index, scale, draw]);

  return (
    <div className="pdf-page" style={{ ...style, ["--total-scale-factor" as string]: scale }}
         role="group" aria-label={`Page ${index + 1} of ${count}`} data-page={index + 1}>
      <div className="pdf-canvas" ref={canvasHost} />
      <div className="pdf-text" ref={textHost} />
      {highlights.length > 0 && (
        <div className="pdf-highlights" aria-hidden="true">
          {highlights.map((h, i) => (
            <div key={h.current ? `current-${pulseKey}` : i} className={h.current ? "pdf-hl-group is-current" : "pdf-hl-group"}>
              {h.rects.map((r, j) => <span key={j} className="pdf-hl" style={rectToPercentStyle(r, rotation)} />)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
