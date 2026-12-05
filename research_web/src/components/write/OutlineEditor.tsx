import {
  ArrowDown, ArrowUp, BookOpen, ChevronDown, ChevronUp, Info, Loader2, MoreHorizontal, PenLine, Plus, RotateCw, Trash2, X,
} from "lucide-react";
import { useId, useState } from "react";
import { useRebuildOutline, useSaveOutline, useWriteDraft } from "../../api/queries";
import type { DraftInfo, DraftOutline, OutlineSection, PerspectiveQuestion } from "../../api/draftTypes";
import {
  addSection, cleanOutline, draftEstimate, estimateFacts, MAX_POINTS, MAX_SECTIONS, moveSection, outlineProblems, removeSection,
  sameOutline, updateSection,
} from "../../lib/draft";
import { Menu } from "../Menu";
import { ActionError } from "./ActionError";
import { useConfirmDelete } from "./DeleteDraftButton";
import { paperLabel, usePaperLabels } from "./usePaperLabels";

const fresh = (draft: DraftInfo): DraftOutline => draft.outline ?? { title: draft.title ?? "", sections: [] };

/** Step 3: the planned outline, editable before anything is written. Sections show as short cards (heading,
 *  goal, points, papers); "Edit" opens one. Changes stay here until "Save" (or "Write draft", which saves first). */
export function OutlineEditor({ draft, onDeleted }: { draft: DraftInfo; onDeleted: () => void }) {
  const save = useSaveOutline(draft.id);
  const write = useWriteDraft(draft.id);
  const rebuild = useRebuildOutline(draft.id);
  const remove = useConfirmDelete(draft, onDeleted);
  const labels = usePaperLabels(draft.topic_id);
  const [outline, setOutline] = useState<DraftOutline>(() => fresh(draft));
  const [editing, setEditing] = useState<Set<string>>(new Set());
  // a new version from the server (saved, or rebuilt elsewhere) replaces the copy being edited (adjusted while
  // rendering, not in an effect: no render with the old copy first)
  const [version, setVersion] = useState(draft.updated_at);
  if (version !== draft.updated_at) {
    setVersion(draft.updated_at);
    setOutline(fresh(draft));
    setEditing(new Set());
  }

  const dirty = !sameOutline(outline, draft.outline);
  const problems = outlineProblems(outline);
  const busy = save.isPending || write.isPending || rebuild.isPending || remove.pending;
  const titleId = useId();
  const estimate = draftEstimate(draft.brief.length ?? "medium", "quick");     // writing never re-asks perspectives

  const toggle = (key: string, open?: boolean) => setEditing((e) => {
    const next = new Set(e);
    if (open ?? !next.has(key)) next.add(key); else next.delete(key);
    return next;
  });
  const saveOutline = () => save.mutate(cleanOutline(outline));
  const writeDraft = async () => {
    try {
      if (dirty) await save.mutateAsync(cleanOutline(outline));
      await write.mutateAsync();
    } catch { /* shown below from the mutation's error */ }
  };
  const rebuildOutline = () => {
    if (!window.confirm(dirty ? "Plan a new outline? Your unsaved changes will be lost." : "Plan a new outline from the papers?")) return;
    rebuild.mutate();
  };
  const add = () => {
    const next = addSection(outline);
    setOutline(next);
    toggle(next.sections[next.sections.length - 1].key, true);            // a new section opens for editing
  };

  // Moving a section moves its DOM node, which can drop keyboard focus: put it back on the same button
  // (or its twin, when the section reached the top or bottom).
  const move = (index: number, by: -1 | 1) => {
    const key = outline.sections[index].key;
    setOutline(moveSection(outline, index, by));
    requestAnimationFrame(() => {
      const same = document.getElementById(`move-${by}-${key}`) as HTMLButtonElement | null;
      (same && !same.disabled ? same : document.getElementById(`move-${-by}-${key}`))?.focus();
    });
  };

  return (
    <div className="outline-editor">
      <p className="write-guide" role="note">
        <Info size={15} />
        <span><strong>This is the plan: nothing is written yet.</strong>{" "}
          Rename, reorder, add or remove sections, and choose which papers each one uses. When it looks right, click
          {" "}<em>Write draft</em>.</span>
      </p>

      <div className="write-field">
        <label className="write-label" htmlFor={titleId}>Title</label>
        <input id={titleId} className="input outline-title" value={outline.title} maxLength={300}
               onChange={(e) => setOutline({ ...outline, title: e.target.value })} />
      </div>

      {!!draft.perspectives?.length && <Perspectives questions={draft.perspectives} />}

      <div className="write-head">
        <h3 className="write-h3">Sections <span className="write-count-badge">{outline.sections.length}</span></h3>
        <span className="spacer" />
        <span className="write-hint">Click a heading to edit it</span>
      </div>
      <ol className="plain outline-sections" aria-label="Sections">
        {outline.sections.map((s, i) => (
          <SectionCard key={s.key} section={s} index={i} count={outline.sections.length} labels={labels}
                       open={editing.has(s.key) || !s.heading.trim()} onToggle={() => toggle(s.key)}
                       onChange={(change) => setOutline(updateSection(outline, i, change))}
                       onMove={(by) => move(i, by)}
                       onRemove={() => setOutline(removeSection(outline, i))} />
        ))}
      </ol>
      <button type="button" className="btn-outline write-add" disabled={outline.sections.length >= MAX_SECTIONS} onClick={add}>
        <Plus size={14} /> Add a section
      </button>

      {problems.length > 0 && (
        <ul className="write-problems" role="status">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
      )}
      <ActionError error={save.error ?? write.error ?? rebuild.error ?? remove.error} />
      <div className="write-actions write-sticky">
        <button type="button" className="primary-button" disabled={busy || problems.length > 0} onClick={writeDraft}>
          {write.isPending ? <Loader2 size={14} className="spin" /> : <PenLine size={14} />} Write draft
        </button>
        <span className="write-sticky-hint">{estimateFacts({ time: estimate.time, calls: outline.sections.length + 2 })}</span>
        <span className="spacer" />
        <button type="button" className="btn-outline" disabled={busy || !dirty || problems.length > 0} onClick={saveOutline}>
          {save.isPending && <Loader2 size={14} className="spin" />} {dirty ? "Save changes" : "Saved"}
        </button>
        <Menu title="More actions" className="btn-outline icon-only" align="right" up
              items={[
                { label: "Plan a new outline", icon: RotateCw, onSelect: rebuildOutline },
                "divider",
                { label: "Delete this draft", icon: Trash2, danger: true, onSelect: remove.run },
              ]}>
          <MoreHorizontal size={16} />
        </Menu>
      </div>
    </div>
  );
}

type SectionProps = {
  section: OutlineSection; index: number; count: number; labels: Map<number, string>; open: boolean;
  onToggle: () => void; onChange: (change: Partial<OutlineSection>) => void; onMove: (by: -1 | 1) => void;
  onRemove: () => void;
};

/** One section: a short summary card, or (open) every field editable. */
function SectionCard({ section: s, index, count, labels, open, onToggle, onChange, onMove, onRemove }: SectionProps) {
  const n = index + 1;
  const points = s.points ?? [];
  const paperIds = s.paper_ids ?? [];
  const unassigned = [...labels.keys()].filter((id) => !paperIds.includes(id));
  const headingId = useId();
  const papers = paperIds.length
    ? paperIds.map((id) => paperLabel(labels, id)).join("; ")
    : "all papers (none chosen)";
  return (
    <li className={open ? "outline-section open" : "outline-section"}>
      <div className="outline-section-head">
        <span className="outline-n" aria-hidden>{n}</span>
        {open ? (
          <>
            <label className="sr-only" htmlFor={headingId}>Section {n} heading</label>
            <input id={headingId} className="input outline-heading" value={s.heading} maxLength={200}
                   placeholder="Section heading" aria-invalid={!s.heading.trim()} autoFocus={!s.heading}
                   onChange={(e) => onChange({ heading: e.target.value })} />
          </>
        ) : (
          <button type="button" className="outline-heading-text" onClick={onToggle}>{s.heading}</button>
        )}
        <button type="button" id={`move--1-${s.key}`} className="icon-button" disabled={index === 0}
                aria-label={`Move section ${n} up`} title="Move up" onClick={() => onMove(-1)}><ArrowUp size={16} /></button>
        <button type="button" id={`move-1-${s.key}`} className="icon-button" disabled={index === count - 1}
                aria-label={`Move section ${n} down`} title="Move down" onClick={() => onMove(1)}><ArrowDown size={16} /></button>
        <button type="button" className="icon-button" disabled={count <= 1}
                aria-label={`Delete section ${n}`} title="Delete section" onClick={onRemove}><Trash2 size={16} /></button>
        <button type="button" className="ghost-button outline-toggle" aria-expanded={open} onClick={onToggle}>
          {open ? <><ChevronUp size={14} /> Done</> : <><ChevronDown size={14} /> Edit</>}
        </button>
      </div>

      {!open && (
        <div className="outline-summary">
          {s.goal && <p className="outline-goal-text">{s.goal}</p>}
          {points.length > 0 && <ul className="outline-point-list">{points.map((p, j) => <li key={j}>{p}</li>)}</ul>}
          <p className="outline-papers-text"><BookOpen size={13} /> <span>Uses {papers}</span></p>
        </div>
      )}

      {open && (
        <div className="outline-fields">
          <label className="mini-label" htmlFor={`${headingId}-goal`}>What should this section do?</label>
          <textarea id={`${headingId}-goal`} className="input outline-goal" rows={2} maxLength={500} value={s.goal ?? ""}
                    placeholder="e.g. Compare what the trials found about dose" onChange={(e) => onChange({ goal: e.target.value })} />

          <span className="mini-label">Key points to cover</span>
          <ul className="plain outline-points">
            {points.map((p, j) => (
              <li key={j}>
                <input className="input" value={p} maxLength={300} aria-label={`Section ${n}, point ${j + 1}`}
                       onChange={(e) => onChange({ points: points.map((q, k) => (k === j ? e.target.value : q)) })} />
                <button type="button" className="icon-button" aria-label={`Remove point ${j + 1}`} title="Remove point"
                        onClick={() => onChange({ points: points.filter((_, k) => k !== j) })}><X size={15} /></button>
              </li>
            ))}
          </ul>
          <button type="button" className="ghost-button" disabled={points.length >= MAX_POINTS}
                  onClick={() => onChange({ points: [...points, ""] })}><Plus size={13} /> Add a point</button>

          <span className="mini-label">Papers this section uses</span>
          <div className="outline-papers">
            {!paperIds.length && <span className="write-hint">None chosen: the writer looks in all papers.</span>}
            {paperIds.map((id) => (
              <span key={id} className="tag outline-paper">
                {paperLabel(labels, id)}
                <button type="button" className="tag-remove" aria-label={`Remove ${paperLabel(labels, id)} from section ${n}`}
                        onClick={() => onChange({ paper_ids: paperIds.filter((x) => x !== id) })}><X size={12} /></button>
              </span>
            ))}
            {unassigned.length > 0 && (
              <select className="outline-add-paper" value="" aria-label={`Add a paper to section ${n}`}
                      onChange={(e) => e.target.value && onChange({ paper_ids: [...paperIds, Number(e.target.value)] })}>
                <option value="">+ Add a paper</option>
                {unassigned.map((id) => <option key={id} value={id}>{paperLabel(labels, id)}</option>)}
              </select>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

/** Deep drafts: the viewpoint questions asked before outlining, and what the papers answered (checked). */
function Perspectives({ questions }: { questions: PerspectiveQuestion[] }) {
  const answered = questions.filter((q) => q.answered).length;
  return (
    <details className="note-details write-card perspectives">
      <summary><strong>What the papers say</strong>
        <span className="write-hint">{questions.length} questions from several viewpoints · {answered} answered</span>
        <ChevronDown size={15} /></summary>
      <ol className="plain perspective-list">
        {questions.map((q, i) => (
          <li key={i}>
            <span className="pill">{q.perspective}</span>
            <p className="perspective-q">{q.question}</p>
            <p className={q.answered ? "perspective-a" : "perspective-a muted"}>
              {q.answered && q.answer ? q.answer : "The papers don't answer this."}
            </p>
          </li>
        ))}
      </ol>
    </details>
  );
}
