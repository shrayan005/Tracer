// The paper map (3 Dec 2026, redrawn 4 Dec): a topic's papers as dots, lines between them. Pure functions, no
// React: which lines exist (from the checked connections + who cites whom), where the dots go and where their
// labels fit. Everything is deterministic: the same topic in the same box always gives the same picture.
import type { Connection, ReportPaper } from "../api/types";

export type Relation = "agree" | "disagree" | "mixed";
export type StudyGroup = "review" | "trial" | "other";

/** Two papers answering the same question(s): agree when their answers match on every shared question,
 *  disagree when they differ on every one, mixed otherwise. */
export type RelationEdge = { a: number; b: number; relation: Relation; questions: { question: string; same: boolean }[] };
/** `citing` lists `cited` in its references. */
export type CiteEdge = { citing: number; cited: number };

const REVIEWS = new Set(["meta_analysis", "systematic_review", "narrative_review"]);
const TRIALS = new Set(["randomized_trial", "non_randomized_trial", "single_arm_trial"]);

export function studyGroup(type: ReportPaper["study_type"]): StudyGroup {
  return REVIEWS.has(type) ? "review" : TRIALS.has(type) ? "trial" : "other";
}

/** Pairs of papers from the connections. A pair "agrees" on a question when the two papers share a stance on it
 *  (a paper with several results on one question may hold more than one). Keys are paper ids, a < b. */
export function relationEdges(connections: Connection[]): RelationEdge[] {
  const pairs = new Map<string, RelationEdge>();
  for (const c of connections) {
    const stances = new Map<number, Set<string>>();
    for (const m of c.members) {
      if (!stances.has(m.paper)) stances.set(m.paper, new Set());
      stances.get(m.paper)!.add(m.stance);
    }
    const ids = [...stances.keys()].sort((x, y) => x - y);
    for (let i = 0; i < ids.length; i++) {
      for (let j = i + 1; j < ids.length; j++) {
        const [a, b] = [ids[i], ids[j]];
        const same = [...stances.get(a)!].some((s) => stances.get(b)!.has(s));
        const key = `${a}-${b}`;
        const edge = pairs.get(key) ?? { a, b, relation: "agree" as Relation, questions: [] };
        if (!edge.questions.some((q) => q.question === c.question)) edge.questions.push({ question: c.question, same });
        pairs.set(key, edge);
      }
    }
  }
  for (const e of pairs.values()) {
    const agree = e.questions.filter((q) => q.same).length;
    e.relation = agree === e.questions.length ? "agree" : agree === 0 ? "disagree" : "mixed";
  }
  return [...pairs.values()];
}

/** Citation links between papers that are on the map, without repeats. */
export function citeEdges(links: CiteEdge[], onMap: Set<number>): CiteEdge[] {
  const seen = new Set<string>();
  return links.filter((l) => {
    const key = `${l.citing}-${l.cited}`;
    if (l.citing === l.cited || !onMap.has(l.citing) || !onMap.has(l.cited) || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** "Chilibeck 2017" from "(Chilibeck et al., 2017)" or "Devries & Phillips, 2014": short enough to sit beside
 *  a dot without running into its neighbours. Anything else is cut to 18 characters. */
export function shortLabel(inText: string): string {
  const s = inText.replace(/^\(|\)$/g, "").trim();
  const m = s.match(/^(.+?)(?:\s+et al\.?|\s*(?:&|and)\s+.+?)?,\s*(\d{4}[a-z]?|n\.d\.)$/);
  if (m) return `${m[1]} ${m[2]}`;
  return s.length > 18 ? s.slice(0, 17) + "…" : s;
}

/** Radius of a paper's dot from its selection score (0..1): 12-20 px, so better papers read as bigger. */
export function radius(score: number): number {
  return 12 + 8 * Math.min(1, Math.max(0, (score - 0.5) / 0.4));
}

/** The papers joined to `id` by any of the lines. */
export function neighbours(id: number, links: [number, number][]): Set<number> {
  const out = new Set<number>();
  for (const [a, b] of links) {
    if (a === id) out.add(b);
    else if (b === id) out.add(a);
  }
  return out;
}

/** Groups of papers joined by lines (directly or through others), each in the order of `ids`. The biggest
 *  group comes first; ties keep the order of their best paper. Papers without any line are left out. */
export function linkedGroups(ids: number[], links: [number, number][]): number[][] {
  const order = new Map(ids.map((id, i) => [id, i]));
  const parent = new Map(ids.map((id) => [id, id]));
  const find = (x: number): number => {
    while (parent.get(x) !== x) x = parent.get(x)!;
    return x;
  };
  const touched = new Set<number>();
  for (const [a, b] of links) {
    if (!order.has(a) || !order.has(b) || a === b) continue;
    touched.add(a); touched.add(b);
    const [ra, rb] = [find(a), find(b)];
    if (ra !== rb) parent.set(order.get(ra)! < order.get(rb)! ? rb : ra, order.get(ra)! < order.get(rb)! ? ra : rb);
  }
  const groups = new Map<number, number[]>();
  for (const id of ids) {
    if (!touched.has(id)) continue;
    const root = find(id);
    if (!groups.has(root)) groups.set(root, []);
    groups.get(root)!.push(id);
  }
  return [...groups.values()].sort((g, h) => h.length - g.length || order.get(g[0])! - order.get(h[0])!);
}

export type Point = { x: number; y: number };
type Box = { x: number; y: number; w: number; h: number };

/** Where everything goes. `tray` holds the papers with no line to any other, laid out in rows: along the
 *  bottom with its top edge in `top` (the map draws a rule and a caption there), or `top` null when nothing is
 *  linked and the rows sit in the middle. null when every paper is linked. */
export type MapLayout = { pos: Map<number, Point>; tray: { top: number | null; ids: number[] } | null };

export const MIN_GAP = 56;     // centre to centre: two of the biggest dots (2 x 20 px) plus room between them
const TRAY_CELL = 104;         // width of one paper in the tray: room for a label like "Chilibeck 2017"
const TRAY_ROW = 64;
const TRAY_HEAD = 30;          // the caption above the tray
const PAD_X = 64, PAD_Y = 40;  // keep dots this far inside their box: labels sit beside or under them
const MAX_UNIT = 200;          // the longest one line may be drawn (px per step between papers)
const MIN_BOX_W = 200;         // a group's slice of the width: narrower and its labels have nowhere to go

/** Positions for `ids` (best paper first) in a width x height box.
 *  - Papers joined by lines are laid out per group with stress majorization: the drawn distance between two
 *    papers follows the number of lines between them, so a paper hanging off one other paper sits next to it
 *    instead of being flung to a corner. Each group is turned so its long side runs along its box.
 *  - Groups share the box side by side (rows when there are many), each sized by its number of papers.
 *  - Papers with no line at all go in a tidy tray along the bottom, in rank order (centred when nothing is
 *    linked at all). */
export function layout(ids: number[], links: [number, number][], width: number, height: number): MapLayout {
  const pos = new Map<number, Point>();
  if (!ids.length) return { pos, tray: null };
  const groups = linkedGroups(ids, links);
  const linked = new Set(groups.flat());
  const loose = ids.filter((id) => !linked.has(id));

  if (!groups.length) {                                   // nothing linked: a centred grid of all the papers
    grid(loose, { x: 0, y: 0, w: width, h: height }, pos, true);
    return { pos, tray: { top: null, ids: loose } };
  }
  let mainH = height;
  let tray: MapLayout["tray"] = null;
  if (loose.length) {
    const cols = Math.max(1, Math.min(loose.length, Math.floor((width - 16) / TRAY_CELL)));
    const trayH = TRAY_HEAD + Math.ceil(loose.length / cols) * TRAY_ROW + 6;
    mainH = Math.max(height - trayH, height * 0.5);
    tray = { top: mainH, ids: loose };
    grid(loose, { x: 0, y: mainH + TRAY_HEAD, w: width, h: height - mainH - TRAY_HEAD }, pos, false);
  }
  const boxes = shareBox(groups.map((g) => g.length), { x: 0, y: 0, w: width, h: mainH });
  groups.forEach((g, i) => placeGroup(g, links, boxes[i], pos));
  return { pos, tray };
}

/** Papers in rows of fixed cells: left-aligned under the tray caption, or centred (each row, and the rows in
 *  the box) when `centre`. */
function grid(ids: number[], box: Box, pos: Map<number, Point>, centre: boolean) {
  const [cell, rowH] = centre ? [TRAY_CELL + 24, TRAY_ROW + 20] : [TRAY_CELL, TRAY_ROW];   // centred: more air
  const cols = Math.max(1, Math.min(ids.length, Math.floor((box.w - 16) / cell)));
  const rows = Math.ceil(ids.length / cols);
  const top = centre ? box.y + (box.h - rows * rowH) / 2 : box.y;
  ids.forEach((id, i) => {
    const [row, col] = [Math.floor(i / cols), i % cols];
    const inRow = Math.min(cols, ids.length - row * cols);
    const left = centre ? box.x + (box.w - inRow * cell) / 2 : box.x + 8;
    pos.set(id, { x: left + col * cell + cell / 2, y: top + row * rowH + 22 });
  });
}

/** Split a box among groups of the given sizes (biggest first): one row when the box is wide enough, more
 *  when there are many groups or a group would get a slice too narrow to draw (a phone). Widths and heights
 *  follow the sizes. */
function shareBox(sizes: number[], box: Box): Box[] {
  const k = sizes.length;
  const assign = (rows: number) => {
    const members: number[][] = Array.from({ length: rows }, () => []);
    const load = new Array(rows).fill(0);
    sizes.forEach((s, i) => {                             // each group to the emptiest row (sizes come sorted)
      const r = load.indexOf(Math.min(...load));
      members[r].push(i); load[r] += s;
    });
    const narrowest = Math.min(...members.flatMap((m, r) => m.map((i) => (box.w * sizes[i]) / load[r])));
    return { members, load, narrowest };
  };
  let rows = Math.min(k, Math.max(1, Math.round(Math.sqrt((k * box.h) / Math.max(box.w, 1)))));
  let plan = assign(rows);
  while (rows < k && plan.narrowest < MIN_BOX_W) plan = assign(++rows);
  const { members, load } = plan;
  const rowWeight = members.map((m) => Math.max(...m.map((i) => sizes[i])));
  const totalH = rowWeight.reduce((a, b) => a + b, 0);
  const out: Box[] = new Array(k);
  let y = box.y;
  members.forEach((m, r) => {
    const h = (box.h * rowWeight[r]) / totalH;
    let x = box.x;
    for (const i of m) {
      const w = (box.w * sizes[i]) / load[r];
      out[i] = { x, y, w, h };
      x += w;
    }
    y += h;
  });
  return out;
}

/** One linked group into its box: stress layout, turned to the box's long side, scaled to fit, then pushed
 *  apart where two dots would touch. */
function placeGroup(group: number[], links: [number, number][], box: Box, pos: Map<number, Point>) {
  const index = new Map(group.map((id, i) => [id, i]));
  const adj: number[][] = group.map(() => []);
  for (const [a, b] of links) {
    const [i, j] = [index.get(a), index.get(b)];
    if (i === undefined || j === undefined || i === j) continue;
    adj[i].push(j); adj[j].push(i);
  }
  const dist = group.map((_, i) => bfs(i, adj));
  let pts = stress(dist, circleStart(adj));
  pts = turn(pts, box.h > box.w * 1.15);
  const inner = { x: box.x + PAD_X, y: box.y + PAD_Y, w: Math.max(box.w - 2 * PAD_X, 1), h: Math.max(box.h - 2 * PAD_Y, 1) };
  pts = fitInto(pts, inner);
  separate(pts, { x: box.x + 28, y: box.y + 24, w: box.w - 56, h: box.h - 48 });
  group.forEach((id, i) => pos.set(id, pts[i]));
}

/** Steps between paper i and every other paper of its group (breadth-first). */
function bfs(start: number, adj: number[][]): number[] {
  const d = new Array(adj.length).fill(Infinity);
  d[start] = 0;
  const queue = [start];
  for (let q = 0; q < queue.length; q++) {
    for (const j of adj[queue[q]]) if (d[j] === Infinity) { d[j] = d[queue[q]] + 1; queue.push(j); }
  }
  return d;
}

/** Start on a circle in breadth-first order from the best paper, so neighbours start next to each other. */
function circleStart(adj: number[][]): Point[] {
  const n = adj.length;
  const order: number[] = [0];
  const seen = new Set([0]);
  for (let q = 0; q < order.length; q++) {
    for (const j of [...adj[order[q]]].sort((a, b) => a - b)) if (!seen.has(j)) { seen.add(j); order.push(j); }
  }
  const r = Math.max(1, n / (2 * Math.PI));
  const out: Point[] = new Array(n);
  order.forEach((i, k) => {
    const a = (2 * Math.PI * k) / n - Math.PI / 2;
    out[i] = { x: r * Math.cos(a), y: r * Math.sin(a) };
  });
  return out;
}

/** Stress majorization (SMACOF, weights 1/d²): move each paper to where its distances to the others best
 *  match the steps between them. A fixed number of rounds and no randomness. */
function stress(dist: number[][], start: Point[], rounds = 250): Point[] {
  const n = start.length;
  let p = start.map((q) => ({ ...q }));
  if (n < 2) return p;
  for (let round = 0; round < rounds; round++) {
    const next: Point[] = new Array(n);
    for (let i = 0; i < n; i++) {
      let sx = 0, sy = 0, sw = 0;
      for (let j = 0; j < n; j++) {
        if (i === j) continue;
        const d = dist[i][j];
        const w = 1 / (d * d);
        let dx = p[i].x - p[j].x, dy = p[i].y - p[j].y;
        let len = Math.hypot(dx, dy);
        if (len < 1e-6) { dx = 1e-3 * (i - j); dy = 1e-3; len = Math.hypot(dx, dy); }   // same spot: nudge apart
        sx += w * (p[j].x + (d * dx) / len);
        sy += w * (p[j].y + (d * dy) / len);
        sw += w;
      }
      next[i] = { x: sx / sw, y: sy / sw };
    }
    p = next;
  }
  return p;
}

/** Rotate so the group's long axis is horizontal (vertical when `upright`), then flip so the best paper
 *  (index 0) sits left and up of the middle: the same group always faces the same way. */
function turn(p: Point[], upright: boolean): Point[] {
  const n = p.length;
  const mx = p.reduce((s, q) => s + q.x, 0) / n, my = p.reduce((s, q) => s + q.y, 0) / n;
  let cxx = 0, cyy = 0, cxy = 0;
  for (const q of p) { cxx += (q.x - mx) ** 2; cyy += (q.y - my) ** 2; cxy += (q.x - mx) * (q.y - my); }
  const angle = 0.5 * Math.atan2(2 * cxy, cxx - cyy) + (upright ? Math.PI / 2 : 0);
  const [c, s] = [Math.cos(-angle), Math.sin(-angle)];
  const out = p.map((q) => ({ x: (q.x - mx) * c - (q.y - my) * s, y: (q.x - mx) * s + (q.y - my) * c }));
  const fx = out[0].x > 1e-9 ? -1 : 1, fy = out[0].y > 1e-9 ? -1 : 1;
  return out.map((q) => ({ x: q.x * fx, y: q.y * fy }));
}

/** Scale into the box around its centre: the same scale both ways, but the short side may stretch up to 1.5x
 *  more to use the room (never past the box, never past MAX_UNIT per step). */
function fitInto(p: Point[], box: Box): Point[] {
  const xs = p.map((q) => q.x), ys = p.map((q) => q.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const [w, h] = [x1 - x0, y1 - y0];
  const sx = w > 1e-6 ? box.w / w : Infinity, sy = h > 1e-6 ? box.h / h : Infinity;
  const s = Math.min(sx, sy, MAX_UNIT);
  const [kx, ky] = [Math.min(sx, s * 1.5, MAX_UNIT * 1.5), Math.min(sy, s * 1.5, MAX_UNIT * 1.5)];
  const [cx, cy] = [box.x + box.w / 2, box.y + box.h / 2];
  return p.map((q) => ({ x: cx + (q.x - (x0 + x1) / 2) * kx, y: cy + (q.y - (y0 + y1) / 2) * ky }));
}

/** Push apart any two dots closer than MIN_GAP, keeping them in the box. */
function separate(p: Point[], box: Box, rounds = 60) {
  for (let round = 0; round < rounds; round++) {
    let moved = false;
    for (let i = 0; i < p.length; i++) {
      for (let j = i + 1; j < p.length; j++) {
        let dx = p[j].x - p[i].x, dy = p[j].y - p[i].y;
        let d = Math.hypot(dx, dy);
        if (d >= MIN_GAP) continue;
        if (d < 1e-6) { dx = 1; dy = (j - i) * 0.1; d = Math.hypot(dx, dy); }
        const push = (MIN_GAP - d) / 2 + 0.5;
        p[i].x -= (dx / d) * push; p[i].y -= (dy / d) * push;
        p[j].x += (dx / d) * push; p[j].y += (dy / d) * push;
        moved = true;
      }
    }
    for (const q of p) {
      q.x = Math.min(box.x + box.w, Math.max(box.x, q.x));
      q.y = Math.min(box.y + box.h, Math.max(box.y, q.y));
    }
    if (!moved) break;
  }
}

/* ---------- labels ---------- */

export type LabelSpot = { x: number; y: number };       // the label's top-left corner
export type LabelInput = { id: number; x: number; y: number; r: number; text: string; sides?: Side[] };
export type Side = "right" | "left" | "below" | "above" | "below-right" | "above-right" | "below-left" | "above-left";
type Rect = { x0: number; y0: number; x1: number; y1: number };

export const LABEL_H = 14;
/** Rough width of a label at 12 px Inter: wide enough that a guess never runs into the next label. */
export const labelWidth = (text: string) => Math.ceil(text.length * 6.9) + 4;
const ALL_SIDES: Side[] = ["right", "left", "below", "above", "below-right", "above-right", "below-left", "above-left"];

/** A spot for each label, best paper first: the first side (in its order of preference) that stays in the
 *  box and clears every dot and every label already placed, crossing as few lines as possible. A label that
 *  fits nowhere gets null: the map then shows only the dot's number (the full name is in the side panel). */
export function placeLabels(items: LabelInput[], lines: [Point, Point][], width: number, height: number):
    Map<number, LabelSpot | null> {
  const out = new Map<number, LabelSpot | null>();
  const placed: Rect[] = [];
  for (const it of items) {
    const w = labelWidth(it.text);
    let best: Rect | null = null, bestCost = Infinity;
    for (const [k, side] of (it.sides ?? ALL_SIDES).entries()) {
      const rect = spot(it, side, w);
      if (rect.x0 < 2 || rect.y0 < 2 || rect.x1 > width - 2 || rect.y1 > height - 2) continue;
      if (placed.some((o) => overlaps(rect, o))) continue;
      if (items.some((o) => rectHitsCircle(rect, o.x, o.y, o.r + 2))) continue;
      const cost = lines.filter(([a, b]) => segmentHitsRect(a, b, rect)).length * 4 + k;   // a crossing costs 4 steps of preference
      if (cost < bestCost) { best = rect; bestCost = cost; }
    }
    if (best) placed.push(best);
    out.set(it.id, best ? { x: best.x0, y: best.y0 } : null);
  }
  return out;
}

function spot(it: LabelInput, side: Side, w: number): Rect {
  const gap = 8, d = it.r * 0.72 + 4;                     // clear of the ring a selected dot gets
  const at = (x0: number, y0: number): Rect => ({ x0, y0, x1: x0 + w, y1: y0 + LABEL_H });
  switch (side) {
    case "right": return at(it.x + it.r + gap, it.y - LABEL_H / 2);
    case "left": return at(it.x - it.r - gap - w, it.y - LABEL_H / 2);
    case "below": return at(it.x - w / 2, it.y + it.r + 5);
    case "above": return at(it.x - w / 2, it.y - it.r - 5 - LABEL_H);
    case "below-right": return at(it.x + d, it.y + d);
    case "above-right": return at(it.x + d, it.y - d - LABEL_H);
    case "below-left": return at(it.x - d - w, it.y + d);
    case "above-left": return at(it.x - d - w, it.y - d - LABEL_H);
  }
}

const overlaps = (a: Rect, b: Rect) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;

function rectHitsCircle(r: Rect, cx: number, cy: number, radius: number) {
  const nx = Math.max(r.x0, Math.min(cx, r.x1)), ny = Math.max(r.y0, Math.min(cy, r.y1));
  return (nx - cx) ** 2 + (ny - cy) ** 2 < radius * radius;
}

/** Does the segment a-b pass through the rectangle? (Liang-Barsky clipping.) */
function segmentHitsRect(a: Point, b: Point, r: Rect): boolean {
  let t0 = 0, t1 = 1;
  const dx = b.x - a.x, dy = b.y - a.y;
  const edges: [number, number][] = [[-dx, a.x - r.x0], [dx, r.x1 - a.x], [-dy, a.y - r.y0], [dy, r.y1 - a.y]];
  for (const [p, q] of edges) {
    if (p === 0) { if (q < 0) return false; continue; }
    const t = q / p;
    if (p < 0) { if (t > t1) return false; if (t > t0) t0 = t; }
    else { if (t < t0) return false; if (t < t1) t1 = t; }
  }
  return true;
}
