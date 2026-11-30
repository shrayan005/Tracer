import { Clock, FileText, Loader2, Sparkles } from "lucide-react";
import { useId, useState } from "react";
import { useCreateDraft } from "../../api/queries";
import type { CitationStyle, DraftAudience, DraftDepth, DraftLength, DraftType } from "../../api/draftTypes";
import { DRAFT_TYPES, draftEstimate } from "../../lib/draft";
import { ActionError } from "./ActionError";
import { WriteSteps } from "./WriteSteps";

const FOCUS_MAX = 300;

type Props = { topicId: number; onCreated: (id: number) => void; onCancel?: () => void };

/** Step 1: what to write. Good defaults, so "Plan the outline" works straight away; each choice says in plain
 *  words what it changes, and the box at the bottom shows what you'll get before anything runs. */
export function NewDraftForm({ topicId, onCreated, onCancel }: Props) {
  const create = useCreateDraft(topicId);
  const [type, setType] = useState<DraftType>("literature_review");
  const [audience, setAudience] = useState<DraftAudience>("students");
  const [length, setLength] = useState<DraftLength>("medium");
  const [depth, setDepth] = useState<DraftDepth>("quick");
  const [style, setStyle] = useState<CitationStyle>("apa");
  const [focus, setFocus] = useState("");
  const focusId = useId();
  const estimate = draftEstimate(length, depth);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (create.isPending) return;
    create.mutate(
      { type, audience, length, depth, citation_style: style, focus: focus.trim() || null },
      { onSuccess: (draft) => onCreated(draft.id) },
    );
  };

  return (
    <form className="doc-card new-draft" onSubmit={submit}>
      <WriteSteps current={0} />
      <div>
        <h2 className="write-h2">What do you want to write?</h2>
        <p className="muted small write-lede">Pick a type; the other choices already have sensible defaults.</p>
      </div>

      <fieldset className="write-field">
        <legend className="sr-only">Type of draft</legend>
        <div className="type-cards">
          {DRAFT_TYPES.map((t) => (
            <label key={t.value} className={t.value === type ? "type-card active" : "type-card"}>
              <input type="radio" name="draft-type" className="sr-only" value={t.value}
                     checked={t.value === type} onChange={() => setType(t.value)} />
              <span className="type-card-title">{t.title}</span>
              <span className="type-card-hint">{t.hint}</span>
            </label>
          ))}
        </div>
      </fieldset>

      <div className="write-options">
        <Choice label="Who will read it?" value={audience} onChange={setAudience}
                options={[["general", "General public"], ["students", "Students"], ["experts", "Experts"]]}
                help={{ general: "Plain words, no jargon.", students: "Clear, explains key terms.",
                        experts: "Technical, assumes the field." }[audience]} />
        <Choice label="How long?" value={length} onChange={setLength}
                options={[["short", "Short"], ["medium", "Medium"], ["long", "Long"]]}
                help={`Up to ${estimate.sections} sections, about ${estimate.words} words.`} />
        <Choice label="How thorough?" value={depth} onChange={setDepth}
                options={[["quick", "Quick"], ["deep", "Deep"]]}
                help={depth === "deep"
                  ? "First asks the papers questions from several viewpoints (like a coach, a sceptic). Better coverage, slower, uses more of today's budget."
                  : "Plans the outline straight from the papers. Fast and cheap: a good first try."} />
        <Choice label="Citation style" value={style} onChange={setStyle}
                options={[["apa", "APA"], ["mla", "MLA"], ["harvard", "Harvard"]]}
                help="Used for the reference list at the end." />
      </div>

      <div className="write-field">
        <label className="write-label" htmlFor={focusId}>Focus on something? <span className="muted">(optional)</span></label>
        <textarea id={focusId} className="input write-focus" rows={2} maxLength={FOCUS_MAX} value={focus}
                  onChange={(e) => setFocus(e.target.value)} placeholder="e.g. “effects in women” or “practical advice for coaches”" />
        {focus.length > FOCUS_MAX * 0.8 && <span className="muted small write-count">{focus.length}/{FOCUS_MAX}</span>}
      </div>

      <div className="write-estimate" aria-live="polite">
        <span><FileText size={14} /> ~{estimate.words} words</span>
        <span><Clock size={14} /> {estimate.time}</span>
        <span><Sparkles size={14} /> ~{estimate.calls} AI calls</span>
      </div>

      <ActionError error={create.error} />
      <div className="write-actions">
        <button type="submit" className="primary-button" disabled={create.isPending}>
          {create.isPending && <Loader2 size={14} className="spin" />} Plan the outline
        </button>
        {onCancel && <button type="button" className="ghost-button" onClick={onCancel}>Cancel</button>}
        <span className="muted small">Nothing is written yet: you'll see and edit the outline first.</span>
      </div>
    </form>
  );
}

/** A labelled row of segmented buttons that act as radio buttons, with one line saying what the choice means. */
function Choice<T extends string>({ label, value, onChange, options, help }: {
  label: string; value: T; onChange: (v: T) => void; options: [T, string][]; help?: string;
}) {
  const id = useId();
  return (
    <div className="write-field write-choice">
      <span className="write-label" id={id}>{label}</span>
      <div className="segmented" role="radiogroup" aria-labelledby={id}>
        {options.map(([v, text]) => (
          <button key={v} type="button" role="radio" aria-checked={v === value}
                  className={v === value ? "seg active" : "seg"} onClick={() => onChange(v)}>{text}</button>
        ))}
      </div>
      {help && <p className="muted small write-help">{help}</p>}
    </div>
  );
}
