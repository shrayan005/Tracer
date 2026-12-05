import {
  AlertTriangle, BookOpen, ChevronDown, CircleCheck, CircleHelp, CircleMinus, Copy, Download, FileText, Lightbulb,
  MoreHorizontal, RefreshCw, RotateCw, Trash2, Type,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useRebuildOutline } from "../../api/queries";
import type { DraftInfo, DraftStats } from "../../api/draftTypes";
import { draftPlainText, draftTypeName, isBusy, referencePieces, titleTag, WRITE_STEPS } from "../../lib/draft";
import type { OpenPaper } from "../CitationChip";
import { Menu } from "../Menu";
import { useToast } from "../Toast";
import { ActionError } from "./ActionError";
import { useConfirmDelete } from "./DeleteDraftButton";
import { DraftParagraph } from "./DraftParagraph";
import { DraftProgress } from "./DraftProgress";
import { DraftSections } from "./DraftSections";
import { paperLabel, usePaperLabels } from "./usePaperLabels";
import { WriteSteps } from "./WriteSteps";

const STYLE_NAMES = { apa: "APA", mla: "MLA", harvard: "Harvard" } as const;
const AUDIENCE_NAMES = { general: "general public", students: "students", experts: "experts" } as const;

type Props = { draft: DraftInfo; onOpen: OpenPaper; onDeleted: () => void; nav: ReactNode };

/** Step 5: the written draft, as a document. A slim toolbar (back, "Step 5 of 5", export on the right), one
 *  line summing up what was checked (with "How to read this" behind a button), then the page itself: serif text
 *  with an author-year citation after every claim (opens the passage, quote highlighted), ⚠ where a check failed
 *  (never hidden). Each section can be revised on its own; while that runs (status "revising") the progress panel
 *  shows under the toolbar, and exporting / other actions wait (the backend answers 409 until it is done). */
export function DraftDocument({ draft, onOpen, onDeleted, nav }: Props) {
  const toast = useToast();
  const rebuild = useRebuildOutline(draft.id);
  const remove = useConfirmDelete(draft, onDeleted);
  const labels = usePaperLabels(draft.topic_id);
  const [markUnclear, setMarkUnclear] = useState(false);
  const uncited = draft.stats?.papers_uncited ?? [];
  const brief = draft.brief;
  const busy = isBusy(draft.status);
  const { tag, text: title } = titleTag(draft.title ?? draft.outline?.title ?? "Draft");

  const copy = async () => {
    try { await navigator.clipboard.writeText(draftPlainText(draft)); toast("Draft copied as text"); }
    catch { toast("Copying was blocked by the browser"); }
  };
  const rebuildOutline = () => {
    if (window.confirm("Plan a new outline? This draft's text is replaced when you write again.")) rebuild.mutate();
  };

  return (
    <article className={markUnclear ? "draft-doc mark-unclear" : "draft-doc"}>
      <div className="draft-toolbar">
        <div className="draft-toolbar-nav">
          {nav}
          <WriteSteps current={WRITE_STEPS.length - 1} compact />
        </div>
        {!busy && (
          <div className="draft-toolbar-actions">
            <button type="button" className="btn-outline" onClick={copy} title="Copy the draft as plain text"><Copy size={14} /> Copy</button>
            <a className="btn-outline" href={`/api/drafts/${draft.id}/export.md`} download title="Download as Markdown (.md)"><FileText size={14} /> Markdown</a>
            <a className="primary-button" href={`/api/drafts/${draft.id}/export.docx`} download title="Download as Word (.docx)"><Download size={14} /> Word</a>
            <Menu title="More actions" className="btn-outline icon-only" align="right"
                  items={[
                    { label: "Plan a new outline", hint: "and write again", icon: RotateCw, onSelect: rebuildOutline },
                    "divider",
                    { label: "Delete this draft", icon: Trash2, danger: true, onSelect: remove.run },
                  ]}>
              <MoreHorizontal size={16} />
            </Menu>
          </div>
        )}
      </div>

      {draft.status === "revising" && <DraftProgress draft={draft} />}
      <ActionError error={rebuild.error ?? remove.error} />
      {draft.status === "done" && draft.error && (
        <div className="notice notice-error" role="alert">
          <AlertTriangle size={16} />
          <span><strong>Revising failed.</strong> {draft.error} The section was kept as it was.</span>
        </div>
      )}

      <CheckSummary stats={draft.stats} markUnclear={markUnclear} onMarkUnclear={() => setMarkUnclear((m) => !m)} />

      <div className="draft-page">
        <header className="draft-head">
          <p className="draft-eyebrow">
            {tag && <span className="draft-tag">{tag}</span>}
            {draftTypeName(brief.type ?? "literature_review")} · for {AUDIENCE_NAMES[brief.audience ?? "students"]} · {STYLE_NAMES[brief.citation_style ?? "apa"]}
            {brief.focus ? ` · focus: ${brief.focus}` : ""}
          </p>
          <h2 className="draft-title">{title}</h2>
        </header>

        {!!draft.lead?.length && <div className="draft-lead"><DraftParagraph parts={draft.lead} onOpen={onOpen} /></div>}

        <DraftSections draft={draft} sections={draft.sections ?? []} onOpen={onOpen} revise={busy ? "busy" : "ready"} />

        {(!!draft.references?.length || uncited.length > 0) && (
          <footer className="draft-foot">
            {!!draft.references?.length && (
              <section className="draft-references" aria-labelledby={`refs-${draft.id}`}>
                <h3 id={`refs-${draft.id}`}>References</h3>
                <ul className="plain">
                  {draft.references.map((r, i) => (
                    <li key={i}>{referencePieces(r).map((p, j) => (p.italic ? <em key={j}>{p.text}</em> : <span key={j}>{p.text}</span>))}</li>
                  ))}
                </ul>
              </section>
            )}
            {uncited.length > 0 && (
              <p className="draft-uncited" id={`uncited-${draft.id}`}>
                <strong>Not used:</strong> {uncited.map((id) => paperLabel(labels, id)).join("; ")}. To include them, plan a
                new outline (More ⋯) and add them to a section.
              </p>
            )}
          </footer>
        )}
      </div>
    </article>
  );
}

/** What was checked, in one line: each count with an icon and a hover explanation; "unclear" can be underlined in
 *  the text; "How to read this" opens the same explanations in full (for touch screens too). */
function CheckSummary({ stats, markUnclear, onMarkUnclear }: {
  stats: DraftStats | undefined; markUnclear: boolean; onMarkUnclear: () => void;
}) {
  const [open, setOpen] = useState(false);
  const s: Partial<DraftStats> = stats ?? {};
  const cited = s.papers_cited ?? 0;
  const uncited = s.papers_uncited?.length ?? 0;
  const CHECKED = "Checked by code against the cited paper: the quote is in the paper and its numbers match.";
  const UNCLEAR = "These passed the checks, but a small local model could not confirm that the quote supports the sentence.";
  return (
    <div className="check-bar" role="group" aria-label="Check summary">
      <div className="check-row">
        <ul className="plain check-items">
          <li className="check-item ok" title={CHECKED}>
            <CircleCheck size={14} /><strong>{s.checked ?? 0}/{s.sentences ?? 0}</strong> sentences checked
          </li>
          <li className="check-item" title={uncited ? `${uncited} not used: listed at the end of the draft.` : "Every paper in this topic is cited."}>
            <BookOpen size={14} /><strong>{cited}/{cited + uncited}</strong> papers cited
          </li>
          {!!s.flagged && (
            <li className="check-item warn" title="A check failed for these sentences (marked ⚠): read their source before using them.">
              <AlertTriangle size={14} /><strong>{s.flagged}</strong> flagged
            </li>
          )}
          {!!s.removed && (
            <li className="check-item warn" title="Sentences that couldn't be checked against the papers were dropped.">
              <CircleMinus size={14} /><strong>{s.removed}</strong> removed
            </li>
          )}
          {!!s.ideas && (
            <li className="check-item" title="The writer's own ideas and reasoning (no citation, shown in a quieter colour): not from a paper, not checked.">
              <Lightbulb size={14} /><strong>{s.ideas}</strong> ideas
            </li>
          )}
          {!!s.words && (
            <li className="check-item" title="Words in the draft's text (headings and references not counted).">
              <Type size={14} /><strong>{s.words.toLocaleString("en")}</strong> words
            </li>
          )}
          {!!s.contradicted_fixed && (
            <li className="check-item" title="Sentences rewritten because the paper said otherwise.">
              <RefreshCw size={14} /><strong>{s.contradicted_fixed}</strong> fixed
            </li>
          )}
          {!!s.unclear && (
            <li>
              <button type="button" className="check-item check-toggle" aria-pressed={markUnclear} onClick={onMarkUnclear}
                      title={`${UNCLEAR} Click to ${markUnclear ? "stop underlining" : "underline"} them in the text.`}>
                <CircleHelp size={14} /><strong>{s.unclear}</strong> unclear
                <span className="check-toggle-hint">{markUnclear ? "· marked" : "· mark"}</span>
              </button>
            </li>
          )}
        </ul>
        <button type="button" className="check-how" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          How to read <ChevronDown size={13} />
        </button>
      </div>
      {open && (
        <ul className="check-note">
          <li>Click an author–year citation to see the exact passage in the paper, highlighted.</li>
          <li><strong>Checked</strong>: code found the sentence's quote in the cited paper, and its numbers match.</li>
          {!!s.flagged && <li><strong>⚠ Flagged</strong>: a check failed for the sentence. Read its source before using it.</li>}
          {!!s.removed && <li><strong>Removed</strong>: sentences that couldn't be checked were dropped; a note under the section says where.</li>}
          {!!s.ideas && <li><strong>Ideas</strong>: sentences without a citation, in a quieter colour, are the writer's own reasoning (interpretations, hypotheses, study ideas). Nothing checked them: treat them as suggestions to think about.</li>}
          {!!s.unclear && <li><strong>Unclear</strong>: the sentence passed the checks, but a small local model could not confirm that the quote supports it. Hover a sentence to see the note, or use <em>mark</em> to underline them all.</li>}
          <li>The wording is machine-written: check every claim before you use or hand in this draft.</li>
        </ul>
      )}
    </div>
  );
}
