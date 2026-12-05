import { describe, expect, it } from "vitest";
import type { DraftInfo, DraftOutline, DraftSection } from "../api/draftTypes";
import type { Citation } from "../api/types";
import {
  addSection, cleanOutline, draftErrorText, draftPlainText, MAX_SECTIONS, moveSection, newSectionKey, outlineProblems,
  removedNote, removeSection, sameOutline, statsText, updateSection, withCitation,
  draftEstimate, draftProgress, plainReference, referencePieces, stepOf,
  customProblem, inOutlineOrder, isBusy, isChecking, refetchDelay, REVISE_CUSTOM_MAX, reviseBody, stageOf, STATUS_TEXT,
  draftDate, estimateFacts, sentenceEnd, titleTag, sectionBlocks,
} from "./draft";

const outline = (n = 3): DraftOutline => ({
  title: "Creatine and ageing",
  sections: Array.from({ length: n }, (_, i) => ({ key: `s${i + 1}`, heading: `H${i + 1}`, goal: "", points: [], paper_ids: [] })),
});
const keys = (o: DraftOutline) => o.sections.map((s) => s.key);

describe("outline editing", () => {
  it("moves a section up and down, not past the ends", () => {
    expect(keys(moveSection(outline(), 1, -1))).toEqual(["s2", "s1", "s3"]);
    expect(keys(moveSection(outline(), 1, 1))).toEqual(["s1", "s3", "s2"]);
    expect(keys(moveSection(outline(), 0, -1))).toEqual(["s1", "s2", "s3"]);
    expect(keys(moveSection(outline(), 2, 1))).toEqual(["s1", "s2", "s3"]);
  });

  it("removes and adds sections with free new-<n> keys, at most 12", () => {
    expect(keys(removeSection(outline(), 0))).toEqual(["s2", "s3"]);
    const added = addSection(addSection(outline(1)));
    expect(keys(added)).toEqual(["s1", "new-1", "new-2"]);
    expect(newSectionKey([{ key: "new-2", heading: "x", goal: "" }])).toBe("new-1");
    expect(addSection(outline(MAX_SECTIONS)).sections).toHaveLength(MAX_SECTIONS);
  });

  it("updates one section without touching the original", () => {
    const o = outline();
    const next = updateSection(o, 1, { heading: "New" });
    expect(next.sections[1].heading).toBe("New");
    expect(o.sections[1].heading).toBe("H2");
  });

  it("cleans text and empty points, and compares after cleaning", () => {
    const o = updateSection(outline(1), 0, { heading: "  H1 ", points: ["a ", " ", ""] });
    expect(cleanOutline(o).sections[0]).toEqual({ key: "s1", heading: "H1", goal: "", points: ["a"], paper_ids: [] });
    expect(sameOutline(updateSection(outline(1), 0, { heading: "H1 " }), outline(1))).toBe(true);
    expect(sameOutline(updateSection(outline(1), 0, { heading: "H9" }), outline(1))).toBe(false);
    expect(sameOutline(outline(1), null)).toBe(false);
  });

  it("finds what stops saving", () => {
    expect(outlineProblems(outline())).toEqual([]);
    expect(outlineProblems({ title: " ", sections: [] })).toEqual(["Give the draft a title.", "Keep at least one section."]);
    const blank = updateSection(updateSection(outline(), 0, { heading: "" }), 2, { heading: "  " });
    expect(outlineProblems(blank)).toEqual(["2 sections have no heading."]);
    expect(outlineProblems(outline(13))).toContain("Use at most 12 sections.");
  });
});

describe("the written draft", () => {
  it("writes the stats line", () => {
    expect(statsText({ sentences: 41, checked: 38, removed: 3, papers_cited: 9, papers_uncited: [7] }))
      .toBe("41 sentences · 38 checked · 3 removed · 9 of 10 papers cited");
    expect(statsText({ sentences: 1, checked: 0, flagged: 1 })).toBe("1 sentence · 0 checked · 1 flagged");
    expect(statsText(undefined)).toBe("0 sentences · 0 checked");
  });

  it("notes removed sentences", () => {
    expect(removedNote(0)).toBeNull();
    expect(removedNote(1)).toBe("1 sentence was removed: it couldn't be checked against the papers.");
    expect(removedNote(2)).toBe("2 sentences were removed: they couldn't be checked against the papers.");
  });

  it("puts the citation before the full stop", () => {
    expect(withCitation("Strength rose.", "(Brose et al., 2003)")).toBe("Strength rose (Brose et al., 2003).");
    expect(withCitation("Did it help?”", "(A, 2001)")).toBe("Did it help (A, 2001)?”");
    expect(withCitation("No stop", "(A, 2001)")).toBe("No stop (A, 2001)");
  });

  it("copies the whole draft as text", () => {
    const citation = { label: "(Brose et al., 2003)" } as Citation;
    const draft = {
      id: 1, topic_id: 1, status: "done", brief: {}, created_at: "", updated_at: "",
      title: "T", lead: [{ text: "Lead.", flags: [] }],
      sections: [{ key: "s1", heading: "H", parts: [{ text: "A claim.", citation, flags: [] }, { text: "Next, more.", kind: "transition" }] }],
      references: ["Brose, A. (2003). …"],
    } as unknown as DraftInfo;
    expect(draftPlainText(draft)).toBe("T\n\nLead.\n\nH\n\nA claim (Brose et al., 2003). Next, more.\n\nReferences\n\nBrose, A. (2003). …");
  });

  it("words the errors", () => {
    expect(draftErrorText(409, "topic is not prepared for questions")).toEqual({ text: "Prepare this topic for questions first (Ask tab).", prepare: true });
    expect(draftErrorText(409, "a draft of this topic is already writing").prepare).toBe(false);
    expect(draftErrorText(429, "daily limit reached").text).toBe("Today's budget is used up: daily limit reached");
  });
});

describe("guidance", () => {
  it("knows which step a draft is at", () => {
    expect(stepOf(null)).toBe(0);
    expect(stepOf({ status: "outlining", outline: null })).toBe(1);
    expect(stepOf({ status: "outline_ready", outline: null })).toBe(2);
    expect(stepOf({ status: "done", outline: null })).toBe(4);
    expect(stepOf({ status: "failed", outline: null })).toBe(1);                    // the outline failed
    expect(stepOf({ status: "failed", outline: { title: "T", sections: [] } })).toBe(3);   // the writing failed
  });

  it("estimates size and cost before starting", () => {
    expect(draftEstimate("short", "quick")).toEqual({ sections: 5, words: "350–450", calls: 8, time: "under a minute" });
    expect(draftEstimate("short", "deep").calls).toBe(45);
    expect(draftEstimate("long", "quick").time).toBe("about a minute");
  });

  it("reads a job's progress from its messages", () => {
    const write = draftProgress(["Gathering evidence for 5 sections", "Writing section 1/5: Intro",
                                 "Writing section 3/5: Dosing"], "write", false);
    expect(write.current).toBe(1);
    expect(write.detail).toBe("Section 3 of 5: Dosing");
    expect(write.fraction).toBeCloseTo(0.38);
    expect(draftProgress(["Polishing: summary", "Draft written: 16 sentences"], "write", false).fraction).toBe(1);
    const deep = draftProgress(["Choosing perspectives", "Perspective 1/4: coach · question 2/9"], "outline", true);
    expect(deep.phases).toEqual(["Ask the papers questions", "Plan the outline"]);
    expect([deep.current, deep.detail]).toEqual([0, "Question 2 of 9"]);
    expect(draftProgress(["Planning the outline"], "outline", false).current).toBe(0);
  });

  it("shows the venue of a reference in italics, and copies it without asterisks", () => {
    expect(referencePieces("Ivy, J. (1979). Caffeine. *J Appl Physiol*. https://x")).toEqual([
      { text: "Ivy, J. (1979). Caffeine. ", italic: false }, { text: "J Appl Physiol", italic: true },
      { text: ". https://x", italic: false }]);
    expect(plainReference("A. *B*.")).toBe("A. B.");
  });
});

describe("draft writer v2", () => {
  it("counts revising as busy and says so", () => {
    expect(isBusy("revising")).toBe(true);
    expect(isBusy("writing")).toBe(true);
    expect(isBusy("outlining")).toBe(true);
    expect(isBusy("done")).toBe(false);
    expect(isBusy("failed")).toBe(false);
    expect(STATUS_TEXT.revising).toBe("Revising…");
    expect(stepOf({ status: "revising", outline: null })).toBe(4);
    expect([stageOf("writing"), stageOf("revising"), stageOf("outlining")]).toEqual(["write", "revise", "outline"]);
  });

  it("shows unclear and fixed contradictions in the stats line", () => {
    expect(statsText({ sentences: 10, checked: 9, unclear: 2, contradicted_fixed: 1 }))
      .toBe("10 sentences · 9 checked · 2 unclear · 1 fixed after a contradiction");
    expect(statsText({ sentences: 10, checked: 10, unclear: 0, contradicted_fixed: 0 })).toBe("10 sentences · 10 checked");
  });

  it("builds the revise body: custom text only with the custom instruction", () => {
    expect(reviseBody("expand")).toEqual({ instruction: "expand", custom: null });
    expect(reviseBody("more_technical", "ignored")).toEqual({ instruction: "more_technical", custom: null });
    expect(reviseBody("custom", "  compare the two studies ")).toEqual({ instruction: "custom", custom: "compare the two studies" });
  });

  it("checks the custom instruction", () => {
    expect(customProblem("   ")).toBe("Say how this section should change.");
    expect(customProblem("x".repeat(REVISE_CUSTOM_MAX))).toBeNull();
    expect(customProblem(` ${"x".repeat(REVISE_CUSTOM_MAX)} `)).toBeNull();          // spaces are trimmed first
    expect(customProblem("x".repeat(REVISE_CUSTOM_MAX + 1))).toBe("Use at most 300 characters.");
  });

  it("orders the sections saved so far like the outline and marks non-final ones", () => {
    const s = (key: string, final?: boolean): DraftSection => ({ key, heading: key, removed: 0, final });
    expect(inOutlineOrder([s("s3"), s("x"), s("s1")], outline()).map((x) => x.key)).toEqual(["s1", "s3", "x"]);
    expect(inOutlineOrder(undefined, null)).toEqual([]);
    expect(isChecking(s("a", false))).toBe(true);
    expect(isChecking(s("a", true))).toBe(false);
    expect(isChecking(s("a"))).toBe(false);                                         // v1 drafts have no `final`
  });

  it("refetches at most once a second", () => {
    expect(refetchDelay(0, 5000)).toBe(0);
    expect(refetchDelay(5000, 5300)).toBe(700);
    expect(refetchDelay(5000, 6000)).toBe(0);
  });

  it("reads multi-section writer calls, refills and revise jobs", () => {
    const multi = draftProgress(["Gathering evidence for 5 sections", "Writing sections 3-4/5: Dosing; Safety"], "write", false);
    expect([multi.current, multi.detail]).toEqual([1, "Sections 3–4 of 5: Dosing; Safety"]);
    const refill = draftProgress(["Writing section 2/5: A", "Section 3 had little evidence: searching for 2 more points"], "write", false);
    expect(refill.detail).toBe("Section 3 had little evidence: searching for 2 more points");
    const revise = draftProgress(["Revising section 2: Dosing"], "revise", false);
    expect(revise.phases).toEqual(["Rewrite the section", "Check it again"]);
    expect([revise.current, revise.detail]).toEqual([0, "Dosing"]);
    expect(draftProgress(["Revising section 2: Dosing", "Checking the new sentences"], "revise", false).current).toBe(1);
    expect(draftProgress(["Revising section 2: Dosing", "Section revised: 6 sentences"], "revise", false).fraction).toBe(1);
  });
});

describe("display helpers", () => {
  it("splits a sentence before its final punctuation", () => {
    expect(sentenceEnd(" Strength rose. ")).toEqual(["Strength rose", "."]);
    expect(sentenceEnd("Did it help?”")).toEqual(["Did it help", "?”"]);
    expect(sentenceEnd("No stop")).toEqual(["No stop", ""]);
  });

  it("finds a leading [tag] in a title, and leaves other titles alone", () => {
    expect(titleTag("[eval] Creatine in older adults")).toEqual({ tag: "eval", text: "Creatine in older adults" });
    expect(titleTag("Creatine [eval]")).toEqual({ tag: null, text: "Creatine [eval]" });
    expect(titleTag("[eval]")).toEqual({ tag: null, text: "[eval]" });
  });

  it("dates a draft with the time for this year's, the year for older ones", () => {
    const now = new Date(2026, 11, 4, 15, 0);
    expect(draftDate(new Date(2026, 11, 4, 9, 5).toISOString(), now)).toBe("Today, 09:05");
    expect(draftDate(new Date(2026, 11, 3, 21, 59).toISOString(), now)).toBe("Yesterday, 21:59");
    expect(draftDate(new Date(2026, 10, 28, 8, 0).toISOString(), now)).toBe("28 Nov, 08:00");
    expect(draftDate(new Date(2025, 2, 4, 8, 0).toISOString(), now)).toBe("4 Mar 2025");
  });

  it("says the estimate as plain facts", () => {
    expect(estimateFacts(draftEstimate("short", "quick"))).toBe("Under a minute · about 8 model calls");
  });

  it("estimates a full paper draft in words", () => {
    expect(draftEstimate("full", "quick")).toEqual({ sections: 9, words: "about 8,000", calls: 11, time: "3–6 minutes" });
    expect(draftEstimate("full", "deep").time).toBe("5–9 minutes");
  });
});

describe("full paper drafts", () => {
  const parts = [
    { text: "Lean mass", kind: "heading" as const, paragraph: 0, flags: [] },
    { text: "It rose.", kind: "idea" as const, paragraph: 0, flags: [] },
    { text: "Then more.", kind: "idea" as const, paragraph: 0, flags: [] },
    { text: "A new paragraph.", kind: "idea" as const, paragraph: 1, flags: [] },
  ];

  it("splits a section into subheadings and paragraphs", () => {
    const blocks = sectionBlocks(parts);
    expect(blocks.map((b) => (b.kind === "heading" ? `# ${b.text}` : b.parts.map((p) => p.text).join(" ")))).toEqual(
      ["# Lean mass", "It rose. Then more.", "A new paragraph."]);
    const claim = (text: string) => ({ text, flags: [], kind: "claim" as const, paragraph: 0 });
    expect(sectionBlocks([claim("One."), claim("Two.")])).toHaveLength(1);       // other drafts: one paragraph
  });

  it("copies subheadings and paragraphs as text, and counts words and ideas", () => {
    const draft = { title: "T", sections: [{ key: "s1", heading: "H", parts }], references: [] } as unknown as DraftInfo;
    expect(draftPlainText(draft)).toBe("T\n\nH\n\nLean mass\n\nIt rose. Then more.\n\nA new paragraph.");
    expect(statsText({ sentences: 2, checked: 2, ideas: 3, words: 8123 })).toBe("2 sentences · 2 checked · 3 ideas · 8,123 words");
  });

  it("reads the full draft's last steps", () => {
    const p = draftProgress(["Writing section 9/9: Conclusion", "Rewriting 4 sentences that failed the check"], "write", false);
    expect(p.current).toBe(2);
  });
});
