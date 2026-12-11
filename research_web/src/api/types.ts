// Friendly names for the types GENERATED from the backend (schema.d.ts, `npm run gen:api`).
// If the backend changes a field, `npm run typecheck` shows every place in the UI that must change.
import type { components } from "./schema";

type S = components["schemas"];
export type UserInfo = S["UserInfo"];
export type AuthProviders = S["AuthProviders"];
/** Step 2 of a login or sign-up: a 6-digit code was emailed (no session until /api/auth/verify). */
export type CodeChallenge = S["CodeChallenge"];
export type Notice = S["Notice"];
/** An MCP client (Claude Code, claude.ai, ...) that logged in through OAuth and can still act as you. */
export type ConnectedApp = S["ConnectedApp"];
export type TopicSummary = S["TopicSummary"];
export type JobInfo = S["JobInfo"];
export type JobDetails = S["JobDetails"];
/** Where a finished job spent its time (GET /api/jobs/{id}/timeline): spans + a summary. */
export type JobTimeline = S["JobTimeline"];
export type TimelineSpan = S["TimelineSpan"];
export type LlmTrace = S["LlmTrace"];
export type UsageInfo = S["UsageInfo"];
export type ResearchReport = S["ResearchReport"];
export type ReportPaper = S["ReportPaper"];
export type PaperDetail = S["PaperDetail"];
export type Answer = S["Answer"];
export type AnswerPart = S["AnswerPart"];
/** A cited passage. `document_id` + `pdf` say whether the PDF viewer can show it (pdf_highlight_contract.md). */
export type Citation = S["Citation"];
export type AgentStepInfo = S["AgentStepInfo"];
export type AskResult = S["AskResult"];
export type ChatInfo = S["ChatInfo"];
export type ChatMessageInfo = S["ChatMessageInfo"];
export type Readiness = S["Readiness"];
export type SearchHit = S["SearchHit"];
export type UploadInfo = S["UploadInfo"];
export type Connection = S["Connection"];
/** Which of a topic's papers cite each other (GET /api/topics/{id}/citations, the paper map). */
export type CitationLinks = S["CitationLinks"];
export type Claim = S["Claim"];
/** Research ideas: new studies the papers point to, each with a code-built how-to guide. */
export type TopicIdeas = S["TopicIdeas"];
export type ResearchIdea = S["ResearchIdea"];
export type EvidenceItem = S["EvidenceItem"];
/** The admin panel (/admin, /api/admin/...): separate admin accounts with their own login and cookie. */
export type AdminMe = S["AdminMe"];
export type AdminOverview = S["AdminOverview"];
export type AdminUser = S["AdminUser"];
export type AdminUserDetail = S["AdminUserDetail"];
export type AdminJob = S["AdminJob"];
export type AdminAction = S["AdminActionInfo"];
export type Budget = S["Budget"];
export type PurposeSpend = S["PurposeSpend"];
export type DayUsage = S["DayUsage"];
export type ActionCost = S["ActionCost"];
export type ActionCosts = S["ActionCosts"];
export type StepShare = S["StepShare"];

/** One AI provider as the backend's circuit breaker sees it (GET /api/llm/status). Written by hand: openapi.json /
 *  schema.d.ts predate this endpoint; after `npm run gen:api` this can become S["ProviderStatus"].
 *  Mirrors ProviderStatus in research_app/app/domain/health.py. */
export type LlmProviderStatus = {
  provider: string;
  model: string;
  state: "ok" | "blocked";
  kind: "minute" | "day" | "dead" | "busy" | null;   // why it is blocked (null while ok)
  seconds_left: number;
  until: string | null;                              // ISO time (UTC) the block ends
  message: string;                                   // user-safe, e.g. "gemini: daily limit reached, free again in about 42 min"
};

/** A step of a streamed answer (POST /api/topics/{id}/ask/stream sends these as `stage` events). Written by hand:
 *  OpenAPI can't describe the events inside a stream. Mirrors AskService._ask_steps in the backend. */
export type AskStage =
  | { step: "searching"; papers: number }
  | { step: "reading"; passages: number; papers: number }
  | { step: "writing" }
  | { step: "checking" };

/** The progress events of a streamed answer, as one discriminated union (written by hand, like AskStage).
 *  `done` and `error` end the stream and are handled by postStream itself, so they are not here. */
export type StreamEvent =
  | { event: "stage"; data: AskStage }
  | { event: "agent"; data: AgentStepInfo }                       // Agent answers: one step of the agent
  | { event: "text"; data: { index: number; text: string } }      // sentence `index` so far (not checked yet)
  | { event: "sentence"; data: { index: number; part: AnswerPart | null } }  // finished and checked; null = dropped
  | { event: "reset"; data: Record<string, never> };              // the streamed JSON was invalid: forget the preview

export const STREAM_EVENTS: readonly StreamEvent["event"][] = ["stage", "agent", "text", "sentence", "reset"];
