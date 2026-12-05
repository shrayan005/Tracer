import { useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type ReactNode } from "react";
import type { ReportPaper } from "../../api/types";
import { bareCitation, studyName } from "../../lib/format";
import {
  LABEL_H, labelWidth, layout, placeLabels, radius, shortLabel, studyGroup,
  type CiteEdge, type LabelInput, type Point, type RelationEdge,
} from "../../lib/paperMap";
import { citeName, LINE_WORDS, type Hover } from "./shared";

type Props = {
  papers: ReportPaper[];
  byId: Map<number, ReportPaper>;
  relations: RelationEdge[];           // the agree / disagree / mixed lines switched on
  cites: CiteEdge[];                   // the citation arrows switched on (empty when citations are off)
  placeBy: [number, number][];         // the lines the dots are placed by (switching a finding off never moves a dot)
  trayCaption: string;
  selected: number | null;
  onSelect: (id: number | null) => void;
  onOpen: (rank: number) => void;
  empty?: ReactNode;             // shown over the dots when there are no lines at all
};

/** The drawing: dots, lines, labels, the tray of unlinked papers, and a tooltip by the pointer. Sized to its
 *  box in real pixels (the layout is redone when the box changes), so text stays 12 px on a phone too. */
export function MapCanvas({ papers, byId, relations, cites, placeBy, trayCaption, selected, onSelect, onOpen, empty }: Props) {
  const stageRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [hover, setHover] = useState<Hover>(null);

  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    observer.observe(el);                                   // also fires once right away
    return () => observer.disconnect();
  }, []);

  const { w, h } = size;
  const ids = useMemo(() => papers.map((p) => p.paper_id), [papers]);
  const placed = useMemo(() => (w && h ? layout(ids, placeBy, w, h) : null), [ids, placeBy, w, h]);
  const pos = placed?.pos;

  // the lines in pixels, for steering labels off them
  const segments = useMemo(() => {
    if (!pos) return [];
    const at = (id: number) => pos.get(id)!;
    return [...relations.map((e) => [at(e.a), at(e.b)]), ...cites.map((e) => [at(e.citing), at(e.cited)])] as [Point, Point][];
  }, [pos, relations, cites]);
  const tray = useMemo(() => new Set(placed?.tray?.ids ?? []), [placed]);
  const labels = useMemo(() => {
    if (!pos) return new Map();
    const items: LabelInput[] = papers.map((p) => ({
      id: p.paper_id, ...pos.get(p.paper_id)!, r: radius(p.score), text: shortLabel(p.in_text),
      sides: tray.has(p.paper_id) ? ["below"] : undefined,
    }));
    return placeLabels(items, segments, w, h);
  }, [papers, pos, segments, tray, w, h]);

  // the paper in focus (pointer or keyboard first, else the selected one) and the papers its lines reach
  const focus = hover?.kind === "paper" ? hover.id : selected;
  const near = useMemo(() => {
    if (focus === null) return null;
    const out = new Set([focus]);
    for (const e of relations) if (e.a === focus || e.b === focus) { out.add(e.a); out.add(e.b); }
    for (const e of cites) if (e.citing === focus || e.cited === focus) { out.add(e.citing); out.add(e.cited); }
    return out;
  }, [focus, relations, cites]);
  const touches = (a: number, b: number) => focus === a || focus === b;
  const lineClass = (a: number, b: number) => (focus === null ? "" : touches(a, b) ? " lit" : " faded");

  const pointer = (e: ReactMouseEvent) => {
    const box = stageRef.current!.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };
  const clearOnBackground = (e: ReactMouseEvent) => {
    if (!(e.target as Element).closest(".node")) onSelect(null);
  };

  return (
    <div className="map-stage" ref={stageRef}>
      {pos && (
        <svg width={w} height={h} className="map-svg" onClick={clearOnBackground}
             role="group" aria-label={`Map of ${papers.length} papers and ${relations.length + cites.length} lines between them`}>
          <defs>
            <marker id="map-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
              <path d="M 0 0 L 10 5 L 0 10 z" className="arrow-head" />
            </marker>
            <marker id="map-arrow-lit" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
              <path d="M 0 0 L 10 5 L 0 10 z" className="arrow-head lit" />
            </marker>
          </defs>

          {placed?.tray && placed.tray.top !== null && (
            <g className="map-tray" aria-hidden="true">
              <line x1={16} x2={w - 16} y1={placed.tray.top} y2={placed.tray.top} />
              <text x={16} y={placed.tray.top + 20}>{trayCaption}</text>
            </g>
          )}

          <g className="edges">
            {cites.map((e) => {
              const lit = focus !== null && touches(e.citing, e.cited);
              const d = arc(pos.get(e.citing)!, pos.get(e.cited)!, radius(byId.get(e.citing)!.score), radius(byId.get(e.cited)!.score));
              return (
                <g key={`c${e.citing}-${e.cited}`} className={`edge-group${lineClass(e.citing, e.cited)}`}
                   onPointerMove={(ev) => { if (ev.pointerType === "mouse") setHover({ kind: "cite", edge: e, at: pointer(ev) }); }}
                   onPointerLeave={() => setHover(null)}>
                  <path d={d} className="edge edge-cite" markerEnd={`url(#${lit ? "map-arrow-lit" : "map-arrow"})`} />
                  <path d={d} className="edge-hit" />
                </g>
              );
            })}
            {relations.map((e) => {
              const [a, b] = trim(pos.get(e.a)!, pos.get(e.b)!, radius(byId.get(e.a)!.score) + 1, radius(byId.get(e.b)!.score) + 1);
              return (
                <g key={`r${e.a}-${e.b}`} className={`edge-group${lineClass(e.a, e.b)}`}
                   onPointerMove={(ev) => { if (ev.pointerType === "mouse") setHover({ kind: "relation", edge: e, at: pointer(ev) }); }}
                   onPointerLeave={() => setHover(null)}>
                  <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} className={`edge edge-${e.relation}${e.questions.length > 1 ? " edge-strong" : ""}`} />
                  <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} className="edge-hit" />
                </g>
              );
            })}
          </g>

          <g className="nodes">
            {papers.map((p) => {
              const at = pos.get(p.paper_id)!;
              const r = radius(p.score);
              const isSel = selected === p.paper_id;
              const faded = near !== null && !near.has(p.paper_id);
              const select = () => onSelect(p.paper_id);
              return (
                <g key={p.paper_id} className={`node${faded ? " faded" : ""}${isSel ? " selected" : ""}`}
                   transform={`translate(${at.x} ${at.y})`} tabIndex={0} role="button" aria-pressed={isSel}
                   aria-label={`${p.rank}. ${bareCitation(p.in_text)}: ${p.paper.title}`}
                   onClick={select} onDoubleClick={() => onOpen(p.rank)}
                   onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); } }}
                   onPointerEnter={(e) => { if (e.pointerType === "mouse") setHover({ kind: "paper", id: p.paper_id }); }}
                   onPointerLeave={() => setHover(null)}
                   onFocus={(e) => { if (e.currentTarget.matches(":focus-visible")) setHover({ kind: "paper", id: p.paper_id }); }}
                   onBlur={() => setHover(null)}>
                  <circle r={r + 10} className="node-hit" />
                  {isSel && <circle r={r + 4.5} className="node-ring" />}
                  <circle r={r} className={`node-dot dot-${studyGroup(p.study_type)}`} />
                  <text className="node-rank" dy="0.35em">{p.rank}</text>
                </g>
              );
            })}
          </g>

          <g className="labels" aria-hidden="true">
            {papers.map((p) => {
              const at = pos.get(p.paper_id)!;
              const text = shortLabel(p.in_text);
              const inFocus = focus === p.paper_id;
              let spot = labels.get(p.paper_id) as { x: number; y: number } | null | undefined;
              if (!spot && !inFocus) return null;
              // the label in focus always shows: under its dot if it had no free spot
              if (!spot) spot = { x: at.x - labelWidth(text) / 2, y: at.y + radius(p.score) + 4 };
              const faded = near !== null && !near.has(p.paper_id);
              return (
                <text key={p.paper_id} x={spot.x} y={spot.y + LABEL_H - 3}
                      className={`node-label${faded ? " faded" : ""}${inFocus ? " focus" : ""}`}>{text}</text>
              );
            })}
          </g>
        </svg>
      )}
      {empty && <div className="map-empty">{empty}</div>}
      {hover && pos && <Tip hover={hover} byId={byId} pos={pos} size={size} />}
    </div>
  );
}

/** The tooltip, beside the dot (or by the pointer for a line), flipped to stay inside the stage. */
function Tip({ hover, byId, pos, size }: {
  hover: NonNullable<Hover>; byId: Map<number, ReportPaper>; pos: Map<number, Point>; size: { w: number; h: number };
}) {
  // a dot's tooltip goes above it (below when near the top), centred on it: its label, beside or under the
  // dot, stays readable. A line's tooltip sits just under the pointer.
  const TIP_W = 280;
  let x: number, top: number | undefined, bottom: number | undefined;
  if (hover.kind === "paper") {
    const at = pos.get(hover.id)!, r = radius(byId.get(hover.id)!.score);
    x = at.x;
    if (at.y > 150) bottom = size.h - (at.y - r - 10);
    else top = at.y + r + 26;
  } else {
    x = hover.at.x;
    if (hover.at.y > size.h - 160) bottom = size.h - hover.at.y + 14;
    else top = hover.at.y + 18;
  }
  const left = Math.max(8, Math.min(x - TIP_W / 2, size.w - TIP_W - 8));
  const style: CSSProperties = { left, top, bottom, width: TIP_W };
  const name = (id: number) => citeName(byId, id);
  let body: ReactNode;
  if (hover.kind === "paper") {
    const p = byId.get(hover.id)!;
    body = (<>
      <span className="map-tip-meta">{p.rank}. {bareCitation(p.in_text)}</span>
      <strong>{p.paper.title}</strong>
      <span className="map-tip-meta">{studyName(p.study_type)} · trust {p.trust.label}</span>
    </>);
  } else if (hover.kind === "cite") {
    body = <span><strong>{name(hover.edge.citing)}</strong> cites <strong>{name(hover.edge.cited)}</strong></span>;
  } else {
    const e = hover.edge;
    body = (<>
      <span className="map-tip-meta">{LINE_WORDS[e.relation].name}</span>
      <span><strong>{name(e.a)}</strong> and <strong>{name(e.b)}</strong></span>
      <ul>{e.questions.map((q) => (
        <li key={q.question}><span className={q.same ? "map-same" : "map-differ"}>{q.same ? "Same answer" : "Different answers"}</span> {q.question}</li>
      ))}</ul>
    </>);
  }
  return <div className="map-tip" role="status" style={style}>{body}</div>;
}

/** The segment between two dots, cut back to their edges. */
function trim(a: Point, b: Point, ra: number, rb: number): [Point, Point] {
  const d = Math.hypot(b.x - a.x, b.y - a.y) || 1;
  const [ux, uy] = [(b.x - a.x) / d, (b.y - a.y) / d];
  return [{ x: a.x + ux * ra, y: a.y + uy * ra }, { x: b.x - ux * rb, y: b.y - uy * rb }];
}

/** A citation as a gentle curve from the citing dot to the cited one (bending to its left, so a pair that cites
 *  both ways draws two separate arcs), ending at the cited dot's edge where the arrowhead goes. */
function arc(a: Point, b: Point, ra: number, rb: number): string {
  const d = Math.hypot(b.x - a.x, b.y - a.y) || 1;
  const bend = Math.min(40, d * 0.14);
  const c = { x: (a.x + b.x) / 2 + ((b.y - a.y) / d) * bend, y: (a.y + b.y) / 2 - ((b.x - a.x) / d) * bend };
  const from = toward(a, c, ra + 2), to = toward(b, c, rb + 3);
  return `M ${from.x.toFixed(1)} ${from.y.toFixed(1)} Q ${c.x.toFixed(1)} ${c.y.toFixed(1)} ${to.x.toFixed(1)} ${to.y.toFixed(1)}`;
}

/** The point `by` px from `p` toward `q`. */
function toward(p: Point, q: Point, by: number): Point {
  const d = Math.hypot(q.x - p.x, q.y - p.y) || 1;
  return { x: p.x + ((q.x - p.x) / d) * by, y: p.y + ((q.y - p.y) / d) * by };
}
