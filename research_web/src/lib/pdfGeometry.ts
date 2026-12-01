// Page geometry for the PDF viewer: the backend gives rectangles normalised 0..1 (origin top-left) on the page
// as stored, unrotated; pdf.js draws the page turned by its /Rotate (0, 90, 180 or 270 degrees clockwise).
// Pure functions, so the mapping (and its inverse) is tested without a browser.
import type { NormRect } from "../api/documents";

export type Rotation = 0 | 90 | 180 | 270;

/** A page as drawn: its size in CSS pixels (already turned, as pdf.js's viewport reports it) and its rotation. */
export type PageBox = { width: number; height: number; rotation: number };

/** A box in CSS pixels, relative to the drawn page's top-left corner. */
export type PixelBox = { left: number; top: number; width: number; height: number };

/** Any angle (pdf.js may report -90 or 450) as one of the four quarter turns. */
export function normaliseRotation(degrees: number): Rotation {
  const r = ((Math.round(degrees / 90) * 90) % 360 + 360) % 360;
  return r as Rotation;
}

const clamp01 = (n: number) => Math.min(1, Math.max(0, n));

/** A point on the unrotated page (u, v in 0..1) -> the same point on the turned page (x, y in 0..1). */
function turn(u: number, v: number, rotation: Rotation): [number, number] {
  switch (rotation) {
    case 90: return [1 - v, u];
    case 180: return [1 - u, 1 - v];
    case 270: return [v, 1 - u];
    default: return [u, v];
  }
}

/** The inverse of `turn`. */
function unturn(x: number, y: number, rotation: Rotation): [number, number] {
  switch (rotation) {
    case 90: return [y, 1 - x];
    case 180: return [1 - x, 1 - y];
    case 270: return [1 - y, x];
    default: return [x, y];
  }
}

/** A normalised rectangle on the unrotated page, as a 0..1 box on the drawn (turned) page. Corners may come in
 *  any order and are clamped to the page. */
export function turnRect(rect: NormRect, rotation: number): NormRect {
  const r = normaliseRotation(rotation);
  const [x0, y0, x1, y1] = rect.map(clamp01);
  const [ax, ay] = turn(x0, y0, r);
  const [bx, by] = turn(x1, y1, r);
  return [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)];
}

/** A normalised rectangle -> pixels on the drawn page. */
export function rectToPixels(rect: NormRect, page: PageBox): PixelBox {
  const [x0, y0, x1, y1] = turnRect(rect, page.rotation);
  return { left: x0 * page.width, top: y0 * page.height, width: (x1 - x0) * page.width, height: (y1 - y0) * page.height };
}

/** Pixels on the drawn page -> a normalised rectangle on the unrotated page (the inverse of rectToPixels). */
export function pixelsToRect(box: PixelBox, page: PageBox): NormRect {
  const r = normaliseRotation(page.rotation);
  const x0 = box.left / page.width, y0 = box.top / page.height;
  const x1 = (box.left + box.width) / page.width, y1 = (box.top + box.height) / page.height;
  const [au, av] = unturn(x0, y0, r);
  const [bu, bv] = unturn(x1, y1, r);
  return [Math.min(au, bu), Math.min(av, bv), Math.max(au, bu), Math.max(av, bv)];
}

/** The smallest box around several (to centre a match that spans a few lines). Null for none. */
export function unionBox(boxes: PixelBox[]): PixelBox | null {
  if (!boxes.length) return null;
  const left = Math.min(...boxes.map((b) => b.left));
  const top = Math.min(...boxes.map((b) => b.top));
  const right = Math.max(...boxes.map((b) => b.left + b.width));
  const bottom = Math.max(...boxes.map((b) => b.top + b.height));
  return { left, top, width: right - left, height: bottom - top };
}

/** A rectangle as CSS percentages of the drawn page: highlights stay put at any zoom without re-measuring. */
export function rectToPercentStyle(rect: NormRect, rotation: number) {
  const [x0, y0, x1, y1] = turnRect(rect, rotation);
  return { left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` };
}

/** Where each page starts in the scrolling column (pages stacked with `gap` between and `pad` around). */
export function pageTops(heights: number[], gap: number, pad: number): number[] {
  const tops: number[] = [];
  let y = pad;
  for (const h of heights) {
    tops.push(y);
    y += h + gap;
  }
  return tops;
}

/** The pages worth drawing: those in view plus `overscan` pages either side (0-based, inclusive). */
export function visiblePages(tops: number[], heights: number[], scrollTop: number, viewHeight: number,
                             overscan = 1): { first: number; last: number; current: number } {
  if (!tops.length) return { first: 0, last: -1, current: 0 };
  const bottom = scrollTop + viewHeight;
  let first = tops.findIndex((t, i) => t + heights[i] > scrollTop);
  if (first < 0) first = tops.length - 1;
  let last = first;
  while (last + 1 < tops.length && tops[last + 1] < bottom) last++;
  // the page under the middle of the view is "the" page (p. 4 of 12)
  const middle = scrollTop + viewHeight / 2;
  let current = first;
  for (let i = first; i <= last; i++) if (tops[i] <= middle) current = i;
  return { first: Math.max(0, first - overscan), last: Math.min(tops.length - 1, last + overscan), current };
}

/** Where the pages sit in the scrolling column (CSS px): the top-left corner and the size of each. */
export type ColumnLayout = { tops: number[]; lefts: number[]; widths: number[]; heights: number[] };

/** A point of the column (CSS px) in one layout -> the same spot of the same page in another (after a zoom): pages
 *  grow, but the gaps and padding between them don't, so a plain ratio drifts. A point between pages counts as
 *  on the page above it. */
export function movePoint(x: number, y: number, from: ColumnLayout, to: ColumnLayout): { x: number; y: number } {
  if (!from.tops.length || from.tops.length !== to.tops.length) return { x, y };
  let i = 0;
  for (let k = 0; k < from.tops.length; k++) if (from.tops[k] <= y) i = k;
  const fx = from.widths[i] ? (x - from.lefts[i]) / from.widths[i] : 0;
  const fy = from.heights[i] ? Math.min(1, (y - from.tops[i]) / from.heights[i]) : 0;
  return { x: to.lefts[i] + fx * to.widths[i], y: to.tops[i] + fy * to.heights[i] };
}

/** The scroll position that puts `box` (on the page starting at `pageTop`, `pageLeft`) in the middle of the view. */
export function centreOn(box: PixelBox, pageTop: number, pageLeft: number, view: { width: number; height: number }) {
  return {
    top: Math.max(0, pageTop + box.top + box.height / 2 - view.height / 2),
    left: Math.max(0, pageLeft + box.left + box.width / 2 - view.width / 2),
  };
}
