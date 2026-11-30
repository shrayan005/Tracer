import { AlertTriangle, CheckCircle2, Copy, Download, FileText, MoreHorizontal, RotateCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { useRebuildOutline } from "../../api/queries";
import type { DraftInfo, DraftPart } from "../../api/draftTypes";
import { draftPlainText, draftTypeName, referencePieces, removedNote } from "../../lib/draft";
import { bareCitation } from "../../lib/format";
import { CitationChip, type OpenPaper } from "../CitationChip";
import { Menu } from "../Menu";
import { useToast } from "../Toast";
import { ActionError } from "./ActionError";
import { useConfirmDelete } from "./DeleteDraftButton";
import { paperLabel, usePaperLabels } from "./usePaperLabels";

const STYLE_NAMES = { apa: "APA", mla: "MLA", harvard: "Harvard" } as const;
const AUDIENCE_NAMES = { general: "general public", students: "students", experts: "experts" } as const;

/** Step 5: the written draft. A short "how to read this" line, what was checked (as tiles), the text with a
 *  citation chip after every claim (opens the passage, quote highlighted), ⚠ where a check failed (never hidden). */
export function DraftDocument({ draft, onOpen, onDeleted }: { draft: DraftInfo; onOpen: OpenPaper; onDeleted: () => void }) {
  const toast = useToast();
  const rebuild = useRebuildOutline(draft.id);
  const remove = useConfirmDelete(draft, onDeleted);
  const labels = usePaperLabels(draft.topic_id);
  const stats = draft.stats;
  const uncited = stats?.papers_uncited ?? [];
  const cited = stats?.papers_cited ?? 0;
  const brief = draft.brief;

  const copy = async () => {
    try { await navigator.clipboard.writeText(draftPlainText(draft)); toast("Draft copied as text"); }
    catch { toast("Copying was blocked by the browser"); }
  };
  const rebuildOutline = () => {
    if (window.confirm("Plan a new outline? This draft's text is replaced when you write again.")) rebuild.mutate();
  };

  return (
    <article className="draft-doc">
      <div className="write-actions draft-toolbar">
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
      </div>
      <ActionError error={rebuild.error ?? remove.error} />

      <div className="draft-checks">
        <Tile good value={`${stats?.checked ?? 0}/${stats?.sentences ?? 0}`} label="sentences checked against the papers" />
        <Tile value={`${cited}/${cited + uncited.length}`} label="papers cited" />
        {!!stats?.removed && <Tile warn value={String(stats.removed)} label="removed: couldn't be checked" />}
        {!!stats?.flagged && <Tile warn value={String(stats.flagged)} label="marked ⚠: check these" />}
      </div>
      <p className="muted small draft-legend">
        <strong>How to read this:</strong> click a source chip after a sentence to see the exact passage it comes from.
        {stats?.flagged ? " ⚠ marks a sentence whose check failed: read its source before using it." : ""}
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

      {(draft.sections ?? []).map((s) => (
        <section key={s.key} className="draft-section">
          <h3>{s.heading}</h3>
          {s.parts?.length
            ? <DraftParagraph parts={s.parts} onOpen={onOpen} />
            : <p className="muted small">Nothing could be written for this section: no passage in the papers matched it.</p>}
          {removedNote(s.removed) && <p className="muted small draft-removed">{removedNote(s.removed)}</p>}
        </section>
      ))}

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

/** A section's sentences as one paragraph. ⚠ opens the flags of that sentence in place (and shows them on hover). */
function DraftParagraph({ parts, onOpen }: { parts: DraftPart[]; onOpen: OpenPaper }) {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const toggle = (i: number) => setOpen((o) => { const n = new Set(o); if (n.has(i)) n.delete(i); else n.add(i); return n; });
  return (
    <p className="draft-text">
      {parts.map((p, i) => {
        const flags = p.flags ?? [];
        return (
          <span key={i} className={flags.length ? "flagged" : undefined}>
            {p.text}
            {p.kind !== "transition" && p.citation && (
              <CitationChip citation={p.citation} onOpen={onOpen} label={`Source: ${p.citation.label}`}>
                {bareCitation(p.citation.label)}
              </CitationChip>
            )}
            {flags.length > 0 && (
              <>
                <button type="button" className="flag-mark flag-button" title={flags.join("\n")} aria-expanded={open.has(i)}
                        aria-label={`A check failed for this sentence: ${open.has(i) ? "hide" : "show"} why`}
                        onClick={() => toggle(i)}><AlertTriangle size={13} /></button>
                {open.has(i) && <span className="draft-flags">{flags.join("; ")}</span>}
              </>
            )}
            {" "}
          </span>
        );
      })}
    </p>
  );
}
