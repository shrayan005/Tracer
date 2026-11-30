// The draft writer's types, GENERATED from the backend (schema.d.ts, `npm run gen:api`), with friendly names.
// The UI reads fields that have a Python default with a fallback (`?? []`, `?? 0`).
import type { components } from "./schema";
import type { Citation } from "./types";

type S = components["schemas"];
export type DraftBrief = S["DraftBrief"];
export type PerspectiveQuestion = S["PerspectiveQuestion"];
export type OutlineSection = S["OutlineSection"];
export type DraftOutline = S["DraftOutline"];
export type DraftPart = S["DraftPart"];
export type DraftSection = S["DraftSection"];
export type DraftStats = S["DraftStats"];
export type DraftInfo = S["DraftInfo"];
export type DraftSummary = S["DraftSummary"];

export type DraftType = NonNullable<DraftBrief["type"]>;
export type DraftAudience = NonNullable<DraftBrief["audience"]>;
export type DraftLength = NonNullable<DraftBrief["length"]>;
export type DraftDepth = NonNullable<DraftBrief["depth"]>;
export type CitationStyle = NonNullable<DraftBrief["citation_style"]>;
export type DraftStatus = DraftInfo["status"];

export type { Citation };
