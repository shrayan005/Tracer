import { CircleMinus } from "lucide-react";
import type { DraftInfo, DraftSection } from "../../api/draftTypes";
import { inOutlineOrder, removedNote, sectionBlocks } from "../../lib/draft";
import type { OpenPaper } from "../CitationChip";
import { DraftParagraph } from "./DraftParagraph";
import { SectionHeading } from "./SectionHeading";

type Props = { draft: DraftInfo; sections: DraftSection[]; onOpen: OpenPaper; revise: "off" | "ready" | "busy" };

/** The draft's sections: heading (with its Revise menu when `revise` isn't "off"), the paragraph (a full draft:
 *  subheadings and several paragraphs), removed note. */
export function DraftSections({ draft, sections, onOpen, revise }: Props) {
  return (
    <>
      {sections.map((s) => (
        <section key={s.key} className="draft-section">
          <SectionHeading draftId={draft.id} section={s} revise={revise} />
          {s.parts?.length
            ? sectionBlocks(s.parts).map((b, i) => (b.kind === "heading"
              ? <h4 key={i} className="draft-subheading">{b.text}</h4>
              : <DraftParagraph key={i} parts={b.parts} onOpen={onOpen} />))
            : <p className="draft-empty">Nothing could be written for this section: no passage in the papers matched it.</p>}
          {removedNote(s.removed) && <p className="draft-removed"><CircleMinus size={13} /> {removedNote(s.removed)}</p>}
        </section>
      ))}
    </>
  );
}

/** While the draft is written: the sections already saved, under the progress panel, set like the finished page
 *  (sources open as usual). */
export function LiveSections({ draft, onOpen }: { draft: DraftInfo; onOpen: OpenPaper }) {
  const sections = inOutlineOrder(draft.sections, draft.outline);
  if (!sections.length) return null;
  const total = draft.outline?.sections.length;
  return (
    <article className="draft-doc draft-live" aria-label="Written so far">
      <p className="draft-live-label">
        <span className="write-eyebrow">Written so far{total ? ` · ${sections.length} of ${total} sections` : ""}</span>
        <span>Sections marked “checking…” may still change.</span>
      </p>
      <div className="draft-page">
        {draft.outline?.title && <h2 className="draft-title">{draft.outline.title}</h2>}
        <DraftSections draft={draft} sections={sections} onOpen={onOpen} revise="off" />
      </div>
    </article>
  );
}
