// Pure helpers for the Write tab: editing an outline, the stats line, plain text for copying, error wording.
// No React: unit-tested (draft.test.ts).
import type { DraftDepth, DraftInfo, DraftLength, DraftOutline, DraftPart, DraftStats, DraftType, OutlineSection } from "../api/draftTypes";

export const MAX_SECTIONS = 12;
export const MAX_POINTS = 8;

export const DRAFT_TYPES: { value: DraftType; title: string; hint: string }[] = [
  { value: "literature_review", title: "Literature review", hint: "what the papers found, theme by theme, where they agree and differ" },
  { value: "explainer", title: "Explainer article", hint: "a readable article for people new to the topic" },
  { value: "research_proposal", title: "Research proposal", hint: "background, the gap, and a study that could fill it" },
  { value: "policy_brief", title: "Policy brief", hint: "the evidence and what it means for decisions, kept short" },
];
export const draftTypeName = (t: DraftType) => DRAFT_TYPES.find((d) => d.value === t)?.title ?? t;

export const STATUS_TEXT: Record<DraftInfo["status"], string> = {
  outlining: "Outlining…", outline_ready: "Outline ready", writing: "Writing…", done: "Done", failed: "Failed",
};
export const isBusy = (status: DraftInfo["status"]) => status === "outlining" || status === "writing";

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

/** "41 sentences · 38 checked · 3 removed · 9 of 10 papers cited" (zero flagged/removed/rewritten left out). */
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
    total ? `${cited} of ${total} papers cited` : null,
  ].filter(Boolean).join(" · ");
}

/** The note under a section whose sentences were dropped, or null. */
export function removedNote(removed: number | undefined): string | null {
  if (!removed) return null;
  return removed === 1
    ? "1 sentence was removed: it couldn't be checked against the papers."
    : `${removed} sentences were removed: they couldn't be checked against the papers.`;
}

/** A cited sentence with its marker before the final full stop: "X rose (Brose et al., 2003)." */
export function withCitation(text: string, label: string): string {
  const t = text.trim();
  const m = /^(.*?)([.!?]+["”’]?)$/s.exec(t);
  return m ? `${m[1]} ${label}${m[2]}` : `${t} ${label}`;
}

const paragraph = (parts: DraftPart[] | undefined) =>
  (parts ?? []).map((p) => (p.citation ? withCitation(p.text, p.citation.label) : p.text.trim())).join(" ");

/** The whole draft as plain text (for "Copy as text"): title, lead, sections, references. */
export function draftPlainText(draft: DraftInfo): string {
  const blocks = [draft.title ?? draft.outline?.title ?? "Draft"];
  if (draft.lead?.length) blocks.push(paragraph(draft.lead));
  for (const s of draft.sections ?? []) blocks.push(`${s.heading}\n\n${paragraph(s.parts)}`);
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
  return { outlining: 1, outline_ready: 2, writing: 3, done: 4 }[draft.status];
}

// sections at most / sentences per section, as in the backend's draft_templates.LENGTHS
const SIZES: Record<DraftLength, { sections: number; lo: number; hi: number }> = {
  short: { sections: 5, lo: 3, hi: 4 }, medium: { sections: 7, lo: 5, hi: 7 }, long: { sections: 9, lo: 8, hi: 10 },
};
const WORDS_PER_SENTENCE = 22;
const round50 = (n: number) => Math.round(n / 50) * 50;

/** What a draft of this size will roughly be and cost, shown before you start. Measured 30 Nov: a short quick
 *  literature review took 14 s and ~8 AI calls; deep adds up to 9 research-agent runs (~4 calls each). */
export function draftEstimate(length: DraftLength, depth: DraftDepth) {
  const s = SIZES[length];
  const deep = depth === "deep";
  return {
    sections: s.sections,
    words: `${round50(s.sections * s.lo * WORDS_PER_SENTENCE).toLocaleString("en")}–${round50(s.sections * s.hi * WORDS_PER_SENTENCE).toLocaleString("en")}`,
    calls: 1 + s.sections + 2 + (deep ? 1 + 9 * 4 : 0),
    time: deep ? "3–6 minutes" : length === "long" ? "about a minute" : "under a minute",
  };
}

/** How far a draft job has got, read from its progress messages (written by the backend's draft_pipeline.py). */
export function draftProgress(messages: string[], stage: "outline" | "write", deep: boolean) {
  const phases = stage === "write" ? ["Find passages", "Write sections", "Check & polish"]
    : deep ? ["Ask the papers questions", "Plan the outline"] : ["Plan the outline"];
  let current = 0, fraction = 0.03, detail: string | null = null;
  for (const m of messages) {
    let x: RegExpExecArray | null;
    if (stage === "write") {
      if (/^Gathering evidence/.test(m)) { current = 0; fraction = 0.08; }
      else if ((x = /^Writing section (\d+)\/(\d+): (.*)/.exec(m))) {
        current = 1; fraction = 0.1 + (0.7 * (Number(x[1]) - 1)) / Number(x[2]); detail = `Section ${x[1]} of ${x[2]}: ${x[3]}`;
      } else if (/^Polishing/.test(m)) { current = 2; fraction = 0.85; detail = null; }
      else if (/^Draft written/.test(m)) { current = phases.length; fraction = 1; detail = null; }
    } else {
      if ((x = /question (\d+)\/(\d+)/.exec(m))) {
        current = 0; fraction = (0.8 * (Number(x[1]) - 1)) / Number(x[2]); detail = `Question ${x[1]} of ${x[2]}`;
      } else if (/^Planning the outline/.test(m)) { current = phases.length - 1; fraction = 0.85; detail = null; }
      else if (/^Outline ready/.test(m)) { current = phases.length; fraction = 1; detail = null; }
    }
  }
  return { phases, current, fraction, detail };
}
