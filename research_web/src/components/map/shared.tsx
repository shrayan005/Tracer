// Words and small helpers shared by the paper map's parts (canvas, side panel, list).
import type { ReportPaper } from "../../api/types";
import { bareCitation } from "../../lib/format";
import type { CiteEdge, Relation, RelationEdge, StudyGroup } from "../../lib/paperMap";

export type LineKind = Relation | "cite";

export const GROUP_NAMES: Record<StudyGroup, string> = { review: "Review", trial: "Trial", other: "Other study" };

/** How each kind of line is named in the key, described, and said about one paper in the side panel. */
export const LINE_WORDS: Record<LineKind, { name: string; hint: string }> = {
  agree: { name: "Agree", hint: "Same answer to a shared question" },
  disagree: { name: "Disagree", hint: "Different answers to a shared question" },
  mixed: { name: "Mixed", hint: "Agree on some shared questions, not others" },
  cite: { name: "Cites", hint: "One lists the other in its references" },
};

export const RELATION_VERB: Record<Relation, string> = {
  agree: "Agrees with", disagree: "Disagrees with", mixed: "Agrees in part with",
};

/** "Chilibeck et al., 2017" for a paper id. */
export const citeName = (byId: Map<number, ReportPaper>, id: number) => bareCitation(byId.get(id)?.in_text ?? "?");

/** What the pointer (or keyboard focus) is on. `at` is the pointer in stage pixels, for lines. */
export type Hover =
  | { kind: "paper"; id: number }
  | { kind: "relation"; edge: RelationEdge; at: { x: number; y: number } }
  | { kind: "cite"; edge: CiteEdge; at: { x: number; y: number } }
  | null;

/** A short sample of a line, as drawn on the map, for keys and lists. */
export function LineSample({ kind, width = 26 }: { kind: LineKind; width?: number }) {
  return (
    <svg width={width} height="10" aria-hidden="true" className="line-sample">
      <line x1="1" y1="5" x2={kind === "cite" ? width - 6 : width - 1} y2="5" className={`edge edge-${kind}`} />
      {kind === "cite" && <path d={`M ${width - 7} 1.5 L ${width - 1} 5 L ${width - 7} 8.5 z`} className="arrow-head" />}
    </svg>
  );
}
