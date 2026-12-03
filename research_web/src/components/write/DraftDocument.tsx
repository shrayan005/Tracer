import { AlertTriangle, CheckCircle2, Copy, Download, FileText, MoreHorizontal, RotateCw, Trash2 } from "lucide-react";
import { useRebuildOutline } from "../../api/queries";
import type { DraftInfo } from "../../api/draftTypes";
import { draftPlainText, draftTypeName, isBusy, referencePieces } from "../../lib/draft";
import type { OpenPaper } from "../CitationChip";
import { Menu } from "../Menu";
import { useToast } from "../Toast";
import { ActionError } from "./ActionError";
import { useConfirmDelete } from "./DeleteDraftButton";
import { DraftParagraph } from "./DraftParagraph";
import { DraftSections } from "./DraftSections";
import { paperLabel, usePaperLabels } from "./usePaperLabels";

const STYLE_NAMES = { apa: "APA", mla: "MLA", harvard: "Harvard" } as const;
const AUDIENCE_NAMES = { general: "general public", students: "students", experts: "experts" } as const;

/** Step 5: the written draft. A short "how to read this" line, what was checked (as tiles), the text with a
 *  citation chip after every claim (opens the passage, quote highlighted), ⚠ where a check failed (never hidden).
 *  Each section can be revised on its own; while that runs (status "revising") the progress panel shows above
 *  this, and exporting / other actions wait (the backend answers 409 until it is done). */
export function DraftDocument({ draft, onOpen, onDeleted }: { draft: DraftInfo; onOpen: OpenPaper; onDeleted: () => void }) {
  const toast = useToast();
  const rebuild = useRebuildOutline(draft.id);
  const remove = useConfirmDelete(draft, onDeleted);
  const labels = usePaperLabels(draft.topic_id);
  const stats = draft.stats;
  const uncited = stats?.papers_uncited ?? [];
  const cited = stats?.papers_cited ?? 0;
  const brief = draft.brief;
  const busy = isBusy(draft.status);

  const copy = async () => {
    try { await navigator.clipboard.writeText(draftPlainText(draft)); toast("Draft copied as text"); }
    catch { toast("Copying was blocked by the browser"); }
  };
  const rebuildOutline = () => {
    if (window.confirm("Plan a new outline? This draft's text is replaced when you write again.")) rebuild.mutate();
  };

  return (
    <article className="draft-doc">
      {!busy && <div className="write-actions draft-toolbar">
        <a className="primary-button" href={`/api/drafts/${draft.id}/export.docx`} download><Download size={14} /> Word (.docx)</a>
        <a className="btn-outline" href={`/api/drafts/${draft.id}/export.md`} download><FileText size={14} /> Markdown</a>
        <button type="button" className="btn-outline" onClick={copy}><Copy size={14} /> Copy text</button>
        <span className="spacer" />
        <Menu title="More actions" className="btn-outline icon-only" align="right"
              items={[
                { label: "Plan a new outline", hint: "and write again", icon: RotateCw, onSelect: rebuildOutline },
                "divider",
                { label: "Delete this draft", icon: Trash2, danger: true, onSelect: remove.run },
              ]}>
          <MoreHorizontal size={16} />
        </Menu>
      </div>}
      <ActionError error={rebuild.error ?? remove.error} />
      {draft.status === "done" && draft.error && (
        <div className="notice notice-error" role="alert">
          <AlertTriangle size={16} />
          <span><strong>Revising failed.</strong> {draft.error} The section was kept as it was.</span>
        </div>
      )}

      <div className="draft-checks">
        <Tile good value={`${stats?.checked ?? 0}/${stats?.sentences ?? 0}`} label="sentences checked against the papers" />
        <Tile value={`${cited}/${cited + uncited.length}`} label="papers cited" />
        {!!stats?.removed && <Tile warn value={String(stats.removed)} label="removed: couldn't be checked" />}
        {!!stats?.flagged && <Tile warn value={String(stats.flagged)} label="marked ⚠: check these" />}
        {!!stats?.unclear && <Tile value={String(stats.unclear)} label="unclear: the local check couldn't confirm (hover the sentence)" />}
        {!!stats?.contradicted_fixed && <Tile value={String(stats.contradicted_fixed)} label="fixed after a contradiction" />}
      </div>
      <p className="muted small draft-legend">
        <strong>How to read this:</strong> click a source chip after a sentence to see the exact passage it comes from.
        {stats?.flagged ? " ⚠ marks a sentence whose check failed: read its source before using it." : ""}
        {stats?.unclear ? " Unclear sentences passed the checks, but a small local model could not confirm the quote supports them: hover one to see the note." : ""}
        {" "}The wording is the AI's: check every claim before you use or hand in this draft.
      </p>

      <header>
        <p className="doc-eyebrow">
          {draftTypeName(brief.type ?? "literature_review")} · for {AUDIENCE_NAMES[brief.audience ?? "students"]} · {STYLE_NAMES[brief.citation_style ?? "apa"]}
          {brief.focus ? ` · focus: ${brief.focus}` : ""}
        </p>
        <h2 className="doc-title">{draft.title ?? draft.outline?.title ?? "Draft"}</h2>
      </header>

      {!!draft.lead?.length && <div className="doc-lead"><DraftParagraph parts={draft.lead} onOpen={onOpen} /></div>}

      <DraftSections draft={draft} sections={draft.sections ?? []} onOpen={onOpen} revise={busy ? "busy" : "ready"} />

      <footer className="draft-foot">
        {!!draft.references?.length && (
          <section className="draft-references">
            <h3>References</h3>
            <ul className="plain">
              {draft.references.map((r, i) => (
                <li key={i}>{referencePieces(r).map((p, j) => (p.italic ? <em key={j}>{p.text}</em> : <span key={j}>{p.text}</span>))}</li>
              ))}
            </ul>
          </section>
        )}
        {uncited.length > 0 && (
          <p className="muted small draft-uncited">
            <strong>Not used:</strong> {uncited.map((id) => paperLabel(labels, id)).join("; ")}. To include them, plan a
            new outline (More ⋯) and add them to a section.
          </p>
        )}
      </footer>
    </article>
  );
}

function Tile({ value, label, good, warn }: { value: string; label: string; good?: boolean; warn?: boolean }) {
  return (
    <div className={`draft-tile${good ? " good" : ""}${warn ? " warn" : ""}`}>
      <span className="draft-tile-value">{good && <CheckCircle2 size={15} />}{warn && <AlertTriangle size={15} />}{value}</span>
      <span className="draft-tile-label">{label}</span>
    </div>
  );
}
