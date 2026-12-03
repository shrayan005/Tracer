import type { DraftInfo, DraftSection } from "../../api/draftTypes";
import { inOutlineOrder, removedNote } from "../../lib/draft";
import type { OpenPaper } from "../CitationChip";
import { DraftParagraph } from "./DraftParagraph";
import { SectionHeading } from "./SectionHeading";

type Props = { draft: DraftInfo; sections: DraftSection[]; onOpen: OpenPaper; revise: "off" | "ready" | "busy" };

/** The draft's sections: heading (with its Revise menu when `revise` isn't "off"), the paragraph, removed note. */
export function DraftSections({ draft, sections, onOpen, revise }: Props) {
  return (
    <>
      {sections.map((s) => (
        <section key={s.key} className="draft-section">
          <SectionHeading draftId={draft.id} section={s} revise={revise} />
          {s.parts?.length
            ? <DraftParagraph parts={s.parts} onOpen={onOpen} />
            : <p className="muted small">Nothing could be written for this section: no passage in the papers matched it.</p>}
          {removedNote(s.removed) && <p className="muted small draft-removed">{removedNote(s.removed)}</p>}
        </section>
      ))}
    </>
  );
}

/** While the draft is written: the sections already saved, under the progress panel (sources open as usual). */
export function LiveSections({ draft, onOpen }: { draft: DraftInfo; onOpen: OpenPaper }) {
  const sections = inOutlineOrder(draft.sections, draft.outline);
  if (!sections.length) return null;
  const total = draft.outline?.sections.length;
  return (
    <article className="doc-card draft-doc draft-live">
      <p className="muted small draft-legend">
        <strong>Written so far{total ? ` (${sections.length} of ${total} sections)` : ""}:</strong> sections marked
        “checking…” may still change.
      </p>
      <DraftSections draft={draft} sections={sections} onOpen={onOpen} revise="off" />
    </article>
  );
}
