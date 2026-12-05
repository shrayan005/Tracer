// Pure helpers for the Write tab: editing an outline, the stats line, plain text for copying, error wording.
// No React: unit-tested (draft.test.ts).
import type {
  DraftDepth, DraftInfo, DraftLength, DraftOutline, DraftPart, DraftSection, DraftStats, DraftStatus, DraftType, OutlineSection,
  ReviseInstruction, ReviseRequest,
} from "../api/draftTypes";

export const MAX_SECTIONS = 12;
export const MAX_POINTS = 8;

export const DRAFT_TYPES: { value: DraftType; title: string; hint: string }[] = [
  { value: "literature_review", title: "Literature review", hint: "what the papers found, theme by theme, where they agree and differ" },
  { value: "explainer", title: "Explainer article", hint: "a readable article for people new to the topic" },
  { value: "research_proposal", title: "Research proposal", hint: "background, the gap, and a study that could fill it" },
  { value: "policy_brief", title: "Policy brief", hint: "the evidence and what it means for decisions, kept short" },
];
export const draftTypeName = (t: DraftType) => DRAFT_TYPES.find((d) => d.value === t)?.title ?? t;

export const STATUS_TEXT: Record<DraftStatus, string> = {
  outlining: "Outlining…", outline_ready: "Outline ready", writing: "Writing…", revising: "Revising…", done: "Done",
  failed: "Failed",
};
/** What the drafts list says about a draft that isn't finished (a done draft needs no label). */
export const LIST_STATUS: Record<Exclude<DraftStatus, "done">, string> = {
  outlining: "Planning the outline…", outline_ready: "Outline to review", writing: "Writing…", revising: "Revising…",
  failed: "Failed",
};

/** "[eval] Creatine and…" -> { tag: "eval", text: "Creatine and…" }: a leading bracketed tag, shown as a small
 *  label next to the title (the title itself is not changed). */
export function titleTag(title: string): { tag: string | null; text: string } {
  const m = /^\[([^[\]]{1,24})\]\s*(\S.*)$/s.exec(title.trim());
  return m ? { tag: m[1], text: m[2] } : { tag: null, text: title };
}

/** When a draft was made, for the list: "Today, 09:59", "Yesterday, 09:59", "3 Dec, 09:59", "3 Dec 2025" (local
 *  time). Drafts made the same day differ only by the time, so it is shown for this year's. */
export function draftDate(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((day(now) - day(date)) / 86_400_000);
  const time = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  if (days === 0) return `Today, ${time}`;
  if (days === 1) return `Yesterday, ${time}`;
  const dm = date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  return date.getFullYear() === now.getFullYear() ? `${dm}, ${time}` : `${dm} ${date.getFullYear()}`;
}

/** A job is working on the draft: nothing else may be started on it (the backend answers 409). */
export const isBusy = (status: DraftStatus) => status === "outlining" || status === "writing" || status === "revising";

// ---------- outline editing (each returns a NEW outline) ----------

/** Swap a section with its neighbour (-1 up, +1 down); unchanged at the ends. */
export function moveSection(outline: DraftOutline, index: number, by: -1 | 1): DraftOutline {
  const to = index + by;
  if (to < 0 || to >= outline.sections.length) return outline;
  const sections = [...outline.sections];
  [sections[index], sections[to]] = [sections[to], sections[index]];
  return { ...outline, sections };
}

export function removeSection(outline: DraftOutline, index: number): DraftOutline {
  return { ...outline, sections: outline.sections.filter((_, i) => i !== index) };
}

/** "new-1", "new-2", …: the first one not used yet (the backend treats "new-…" keys as sections added by you). */
export function newSectionKey(sections: OutlineSection[]): string {
  const used = new Set(sections.map((s) => s.key));
  let n = 1;
  while (used.has(`new-${n}`)) n++;
  return `new-${n}`;
}

export function addSection(outline: DraftOutline): DraftOutline {
  if (outline.sections.length >= MAX_SECTIONS) return outline;
  const section: OutlineSection = { key: newSectionKey(outline.sections), heading: "", goal: "", points: [], paper_ids: [] };
  return { ...outline, sections: [...outline.sections, section] };
}

export function updateSection(outline: DraftOutline, index: number, change: Partial<OutlineSection>): DraftOutline {
  return { ...outline, sections: outline.sections.map((s, i) => (i === index ? { ...s, ...change } : s)) };
}

/** Trim the text, drop empty points: what is saved. */
export function cleanOutline(outline: DraftOutline): DraftOutline {
  return {
    title: outline.title.trim(),
    sections: outline.sections.map((s) => ({
      key: s.key,
      heading: s.heading.trim(),
      goal: (s.goal ?? "").trim(),
      points: (s.points ?? []).map((p) => p.trim()).filter(Boolean),
      paper_ids: s.paper_ids ?? [],
    })),
  };
}

/** What stops this outline from being saved (empty = fine). Mirrors the backend's limits. */
export function outlineProblems(outline: DraftOutline): string[] {
  const problems: string[] = [];
  if (!outline.title.trim()) problems.push("Give the draft a title.");
  if (!outline.sections.length) problems.push("Keep at least one section.");
  if (outline.sections.length > MAX_SECTIONS) problems.push(`Use at most ${MAX_SECTIONS} sections.`);
  const empty = outline.sections.filter((s) => !s.heading.trim()).length;
  if (empty) problems.push(empty === 1 ? "One section has no heading." : `${empty} sections have no heading.`);
  return problems;
}

/** Did the user change anything (after cleaning, so a stray space doesn't count)? */
export const sameOutline = (a: DraftOutline | null | undefined, b: DraftOutline | null | undefined) =>
  !!a && !!b && JSON.stringify(cleanOutline(a)) === JSON.stringify(cleanOutline(b));

// ---------- the written draft ----------

/** "41 sentences · 38 checked · 3 removed · 2 unclear · 9 of 10 papers cited" (zero counts left out). */
export function statsText(stats: Partial<DraftStats> | undefined): string {
  const s: Partial<DraftStats> = stats ?? {};
  const cited = s.papers_cited ?? 0;
  const total = cited + (s.papers_uncited?.length ?? 0);
  return [
    `${s.sentences ?? 0} ${s.sentences === 1 ? "sentence" : "sentences"}`,
    `${s.checked ?? 0} checked`,
    s.flagged ? `${s.flagged} flagged` : null,
    s.removed ? `${s.removed} removed` : null,
    s.rewritten ? `${s.rewritten} rewritten` : null,
    s.unclear ? `${s.unclear} unclear` : null,
    s.contradicted_fixed ? `${s.contradicted_fixed} fixed after a contradiction` : null,
    s.ideas ? `${s.ideas} ${s.ideas === 1 ? "idea" : "ideas"}` : null,
    total ? `${cited} of ${total} papers cited` : null,
    s.words ? `${s.words.toLocaleString("en")} words` : null,
  ].filter(Boolean).join(" · ");
}

/** Shown on a sentence whose quote the local NLI check (support_check.py) could neither confirm nor refute. */
export const UNCLEAR_NOTE = "The local check could not confirm the quote supports this";
/** Shown on a full draft's uncited sentence: the writer's own reasoning (draft_longform.py), never checked. */
export const IDEA_NOTE = "The writer's own idea or reasoning: not from a paper, not checked";

/** A section's parts as blocks to show: subheadings, and paragraphs (parts with the same `paragraph` number, in
 *  order). Drafts that aren't "full" have no headings and all parts in paragraph 0: one paragraph, as before. */
export type SectionBlock = { kind: "heading"; text: string } | { kind: "paragraph"; parts: DraftPart[] };
export function sectionBlocks(parts: DraftPart[] | undefined): SectionBlock[] {
  const out: SectionBlock[] = [];
  let run: DraftPart[] = [];
  const flush = () => { if (run.length) out.push({ kind: "paragraph", parts: run }); run = []; };
  for (const p of parts ?? []) {
    if (p.kind === "heading") { flush(); out.push({ kind: "heading", text: p.text }); continue; }
    if (run.length && (p.paragraph ?? 0) !== (run[run.length - 1].paragraph ?? 0)) flush();
    run.push(p);
  }
  flush();
  return out;
}

/** Saved before its rewrite/polish (sections appear while the draft is written): its checks may still change it. */
export const isChecking = (section: Pick<DraftSection, "final">) => section.final === false;

/** The sections saved so far, in the outline's order (they are saved as each writer call is checked, in any order);
 *  sections not in the outline go last. */
export function inOutlineOrder(sections: DraftSection[] | undefined, outline: DraftOutline | null | undefined): DraftSection[] {
  const order = new Map((outline?.sections ?? []).map((s, i) => [s.key, i]));
  const at = (s: DraftSection) => order.get(s.key) ?? Number.MAX_SAFE_INTEGER;
  return [...(sections ?? [])].sort((a, b) => at(a) - at(b));
}

/** The note under a section whose sentences were dropped, or null. */
export function removedNote(removed: number | undefined): string | null {
  if (!removed) return null;
  return removed === 1
    ? "1 sentence was removed: it couldn't be checked against the papers."
    : `${removed} sentences were removed: they couldn't be checked against the papers.`;
}

/** A sentence split before its final punctuation, so a citation can go inside it: ["X rose", "."]
 *  (["No stop", ""] when it has none). */
export function sentenceEnd(text: string): [string, string] {
  const t = text.trim();
  const m = /^(.*?)([.!?]+["”’]?)$/s.exec(t);
  return m ? [m[1], m[2]] : [t, ""];
}

/** A cited sentence with its marker before the final full stop: "X rose (Brose et al., 2003)." */
export function withCitation(text: string, label: string): string {
  const [body, end] = sentenceEnd(text);
  return `${body} ${label}${end}`;
}

const paragraph = (parts: DraftPart[] | undefined) =>
  (parts ?? []).map((p) => (p.citation ? withCitation(p.text, p.citation.label) : p.text.trim())).join(" ");

/** The whole draft as plain text (for "Copy as text"): title, lead, sections (with a full draft's subheadings
 *  and paragraphs), references. */
export function draftPlainText(draft: DraftInfo): string {
  const blocks = [draft.title ?? draft.outline?.title ?? "Draft"];
  if (draft.lead?.length) blocks.push(paragraph(draft.lead));
  for (const s of draft.sections ?? []) {
    const body = sectionBlocks(s.parts).map((b) => (b.kind === "heading" ? b.text : paragraph(b.parts)));
    blocks.push([s.heading, ...body].join("\n\n"));
  }
  if (draft.references?.length) blocks.push(`References\n\n${draft.references.map(plainReference).join("\n")}`);
  return blocks.join("\n\n");
}

/** What to tell the user when a draft request fails. `prepare` = show a way to the Ask tab. */
export function draftErrorText(status: number | undefined, message: string): { text: string; prepare: boolean } {
  if (status === 409 && /prepar|question/i.test(message)) {
    return { text: "Prepare this topic for questions first (Ask tab).", prepare: true };
  }
  if (status === 429) return { text: `Today's budget is used up: ${message}`, prepare: false };
  return { text: message, prepare: false };
}

// ---------- revising one section of a done draft ----------

export const REVISE_CUSTOM_MAX = 300;          // the backend's limit for the custom instruction

export const REVISE_OPTIONS: { value: Exclude<ReviseInstruction, "custom">; label: string; hint: string }[] = [
  { value: "expand", label: "Expand", hint: "more detail from its papers" },
  { value: "simplify", label: "Simplify", hint: "plainer words" },
  { value: "shorten", label: "Shorten", hint: "fewer sentences" },
  { value: "more_technical", label: "More technical", hint: "for experts" },
];

/** What stops a custom instruction from being sent (null = fine). */
export function customProblem(text: string): string | null {
  const t = text.trim();
  if (!t) return "Say how this section should change.";
  if (t.length > REVISE_CUSTOM_MAX) return `Use at most ${REVISE_CUSTOM_MAX} characters.`;
  return null;
}

/** The body of POST /api/drafts/{id}/sections/{key}/revise: `custom` only with the "custom" instruction. */
export const reviseBody = (instruction: ReviseInstruction, custom = ""): ReviseRequest =>
  instruction === "custom" ? { instruction, custom: custom.trim() } : { instruction, custom: null };

/** How long to wait before fetching the draft again on a job event, so a burst of events costs at most one
 *  GET per `gap` ms (0 = now). */
export const refetchDelay = (lastAt: number, now: number, gap = 1000) => Math.max(0, lastAt + gap - now);

// ---------- references (the venue comes in Markdown italics: "*Journal of Sports Sciences*") ----------

/** A reference split into plain and italic pieces, for showing it with real italics. */
export const referencePieces = (ref: string) =>
  ref.split("*").map((text, i) => ({ text, italic: i % 2 === 1 })).filter((p) => p.text);

export const plainReference = (ref: string) => ref.replace(/\*/g, "");

// ---------- guidance: where you are, what a draft will cost, how far a job has got ----------

export const WRITE_STEPS = ["Choose", "Plan", "Edit outline", "Write", "Read & export"] as const;

/** Which of WRITE_STEPS a draft is at (0 = the form). A failed draft sits at the step that failed. */
export function stepOf(draft: Pick<DraftInfo, "status" | "outline"> | null): number {
  if (!draft) return 0;
  if (draft.status === "failed") return draft.outline ? 3 : 1;
  return { outlining: 1, outline_ready: 2, writing: 3, revising: 4, done: 4 }[draft.status];
}

// sections at most / sentences per section, as in the backend's draft_templates.LENGTHS. "full" counts words
// instead (settings.draft_full_words): its sentence range is only what a sentence-based estimate would say
const SIZES: Record<DraftLength, { sections: number; lo: number; hi: number }> = {
  short: { sections: 5, lo: 3, hi: 4 }, medium: { sections: 7, lo: 5, hi: 7 }, long: { sections: 9, lo: 8, hi: 10 },
  full: { sections: 9, lo: 30, hi: 40 },
};
/** The words a full paper draft aims for (the backend's settings.draft_full_words). */
export const FULL_WORDS = 8000;
const WORDS_PER_SENTENCE = 22;
const round50 = (n: number) => Math.round(n / 50) * 50;

/** What a draft of this size will roughly be and cost, shown before you start. Measured 30 Nov: a short quick
 *  literature review took 14 s and ~8 AI calls; deep adds up to 9 research-agent runs (~4 calls each). */
export function draftEstimate(length: DraftLength, depth: DraftDepth) {
  const s = SIZES[length];
  const deep = depth === "deep";
  if (length === "full") {
    // one writer call per section, the outline and at most one rewrite; each section is a long reply
    return {
      sections: s.sections,
      words: `about ${FULL_WORDS.toLocaleString("en")}`,
      calls: 1 + s.sections + 1 + (deep ? 1 + 9 * 4 : 0),
      time: deep ? "5–9 minutes" : "3–6 minutes",
    };
  }
  return {
    sections: s.sections,
    words: `${round50(s.sections * s.lo * WORDS_PER_SENTENCE).toLocaleString("en")}–${round50(s.sections * s.hi * WORDS_PER_SENTENCE).toLocaleString("en")}`,
    calls: 1 + s.sections + 2 + (deep ? 1 + 9 * 4 : 0),
    time: deep ? "3–6 minutes" : length === "long" ? "about a minute" : "under a minute",
  };
}

/** The estimate as plain facts: "Under a minute · about 10 model calls". */
export const estimateFacts = (e: { time: string; calls: number }) =>
  `${e.time[0].toUpperCase()}${e.time.slice(1)} · about ${e.calls} model calls`;

export type DraftStage = "outline" | "write" | "revise";

/** The job stage a draft's status means (the progress panel's wording and phases). */
export const stageOf = (status: DraftStatus): DraftStage =>
  status === "writing" ? "write" : status === "revising" ? "revise" : "outline";

const PHASES: Record<Exclude<DraftStage, "outline">, string[]> = {
  write: ["Find passages", "Write sections", "Check & polish"],
  revise: ["Rewrite the section", "Check it again"],
};

/** How far a draft job has got, read from its progress messages (written by the backend's draft_pipeline.py).
 *  v2: one writer call may write several sections ("Writing sections 1-2/5: A; B"), a thin section may be refilled
 *  ("Section 3 had little evidence: …"), and a revise job rewrites one section. */
export function draftProgress(messages: string[], stage: DraftStage, deep: boolean) {
  const phases = stage === "outline" ? (deep ? ["Ask the papers questions", "Plan the outline"] : ["Plan the outline"])
    : PHASES[stage];
  let current = 0, fraction = 0.03, detail: string | null = null;
  for (const m of messages) {
    let x: RegExpExecArray | null;
    if (stage === "write") {
      if (/^Gathering evidence/.test(m)) { current = 0; fraction = 0.08; }
      else if ((x = /^Writing sections? (\d+)(?:\s*[-–]\s*(\d+))?\/(\d+): (.*)/.exec(m))) {
        const [from, to, of] = [x[1], x[2], x[3]];
        current = 1; fraction = 0.1 + (0.7 * (Number(from) - 1)) / Number(of);
        detail = to ? `Sections ${from}–${to} of ${of}: ${x[4]}` : `Section ${from} of ${of}: ${x[4]}`;
      } else if (/^Section \d+ had little evidence/.test(m)) { current = 1; detail = m; }
      else if (/^(Rewriting \d+ sentence|Checking for repeated)/.test(m)) { current = 2; fraction = 0.88; detail = m; }
      else if (/^Polishing/.test(m)) { current = 2; fraction = 0.85; detail = null; }
      else if (/^Draft written/.test(m)) { current = phases.length; fraction = 1; detail = null; }
    } else if (stage === "revise") {
      // the revise job's messages are new in v2: matched loosely, so a reworded message still moves the bar
      if (/^(Section revised|Revised|Draft written|Done)/i.test(m)) { current = phases.length; fraction = 1; detail = null; }
      else if ((x = /^Revising section[^:]*: (.*)/i.exec(m))) { current = 0; fraction = Math.max(fraction, 0.2); detail = x[1]; }
      else if (/check|support|rewrit/i.test(m)) { current = 1; fraction = Math.max(fraction, 0.7); detail = null; }
      else if (current === 0) fraction = Math.min(0.6, fraction + 0.15);
    } else {
      if ((x = /question (\d+)\/(\d+)/.exec(m))) {
        current = 0; fraction = (0.8 * (Number(x[1]) - 1)) / Number(x[2]); detail = `Question ${x[1]} of ${x[2]}`;
      } else if (/^Planning the outline/.test(m)) { current = phases.length - 1; fraction = 0.85; detail = null; }
      else if (/^Outline ready/.test(m)) { current = phases.length; fraction = 1; detail = null; }
    }
  }
  return { phases, current, fraction, detail };
}
