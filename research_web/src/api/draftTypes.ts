// The draft writer's types, GENERATED from the backend (schema.d.ts, `npm run gen:api`), with friendly names.
// The UI reads fields that have a Python default with a fallback (`?? []`, `?? 0`).
import type { components } from "./schema";
import type { Citation } from "./types";

type S = components["schemas"];

// Draft writer v2 (docs/draft_writer_v2_plan.md): fields and the "revising" status added by hand until schema.d.ts
// is regenerated. Written as Omit<generated> & {optional v2 fields}, so they still fit once the generated types
// have them (then this only makes them optional, which the UI reads with a fallback anyway).
export type DraftSupport = "supported" | "unclear" | "contradicted";
export type DraftStatus = S["DraftInfo"]["status"] | "revising";
export type DraftPart = Omit<S["DraftPart"], "support"> & { support?: DraftSupport | null };
export type DraftSection = Omit<S["DraftSection"], "parts" | "final"> & { parts?: DraftPart[]; final?: boolean };
export type DraftStats = Omit<S["DraftStats"], "unclear" | "contradicted_fixed"> & { unclear?: number; contradicted_fixed?: number };
export type DraftInfo = Omit<S["DraftInfo"], "status" | "lead" | "sections" | "stats"> & {
  status: DraftStatus; lead?: DraftPart[]; sections?: DraftSection[]; stats?: DraftStats;
};
export type DraftSummary = Omit<S["DraftSummary"], "status"> & { status: DraftStatus };
/** POST /api/drafts/{id}/sections/{key}/revise */
export type ReviseInstruction = "expand" | "simplify" | "shorten" | "more_technical" | "custom";
export type ReviseRequest = { instruction: ReviseInstruction; custom: string | null };

export type DraftBrief = S["DraftBrief"];
export type PerspectiveQuestion = S["PerspectiveQuestion"];
export type OutlineSection = S["OutlineSection"];
export type DraftOutline = S["DraftOutline"];

export type DraftType = NonNullable<DraftBrief["type"]>;
export type DraftAudience = NonNullable<DraftBrief["audience"]>;
export type DraftLength = NonNullable<DraftBrief["length"]>;
export type DraftDepth = NonNullable<DraftBrief["depth"]>;
export type CitationStyle = NonNullable<DraftBrief["citation_style"]>;

export type { Citation };
