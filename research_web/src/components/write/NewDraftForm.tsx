import { Loader2 } from "lucide-react";
import { useId, useState } from "react";
import { useCreateDraft } from "../../api/queries";
import type { CitationStyle, DraftAudience, DraftDepth, DraftLength, DraftType } from "../../api/draftTypes";
import { DRAFT_TYPES, draftEstimate, estimateFacts } from "../../lib/draft";
import { ActionError } from "./ActionError";
import { WriteSteps } from "./WriteSteps";

const FOCUS_MAX = 300;

/** initialType / initialFocus: a preset, e.g. a research idea's "Write as a proposal" (type + its question). */
type Props = { topicId: number; onCreated: (id: number) => void; onCancel?: () => void;
               initialType?: DraftType; initialFocus?: string };

/** Step 1: what to write. Good defaults, so "Plan the outline" works straight away; each choice says in plain
 *  words what it changes, and the line by the button says how long it takes and how many model calls it uses. */
export function NewDraftForm({ topicId, onCreated, onCancel, initialType, initialFocus }: Props) {
  const create = useCreateDraft(topicId);
  const [type, setType] = useState<DraftType>(initialType ?? "literature_review");
  const [audience, setAudience] = useState<DraftAudience>("students");
  const [length, setLength] = useState<DraftLength>("medium");
  const [depth, setDepth] = useState<DraftDepth>("quick");
  const [style, setStyle] = useState<CitationStyle>("apa");
  const [focus, setFocus] = useState((initialFocus ?? "").slice(0, FOCUS_MAX));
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
    <form className="write-card new-draft" onSubmit={submit}>
      <WriteSteps current={0} />
      <div>
        <h2 className="write-h2">What do you want to write?</h2>
        <p className="write-lede">Pick a type; the other choices already have sensible defaults.</p>
      </div>

      <fieldset className="write-field">
        <legend className="sr-only">Type of draft</legend>
        <div className="type-cards">
          {DRAFT_TYPES.map((t) => (
            <label key={t.value} className={t.value === type ? "type-card active" : "type-card"}>
              <input type="radio" name="draft-type" className="sr-only" value={t.value}
                     checked={t.value === type} onChange={() => setType(t.value)} />
              <span className="type-card-radio" aria-hidden />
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
                options={[["short", "Short"], ["medium", "Medium"], ["long", "Long"], ["full", "Full paper"]]}
                help={length === "full"
                  ? `A first draft of a whole paper: ${estimate.words} words in about ${estimate.sections} sections with subsections. Facts cite the papers; the writer's own ideas are allowed and marked.`
                  : `Up to ${estimate.sections} sections, about ${estimate.words} words.`} />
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
        <label className="write-label" htmlFor={focusId}>Focus on something? <span className="write-optional">Optional</span></label>
        <textarea id={focusId} className="input write-focus" rows={2} maxLength={FOCUS_MAX} value={focus}
                  onChange={(e) => setFocus(e.target.value)} placeholder="e.g. “effects in women” or “practical advice for coaches”" />
        {focus.length > FOCUS_MAX * 0.8 && <span className="write-count">{focus.length}/{FOCUS_MAX}</span>}
      </div>

      <ActionError error={create.error} />
      <div className="new-draft-foot">
        <p className="new-draft-facts" aria-live="polite">
          <span>{estimateFacts(estimate)}</span>
          <span className="new-draft-note">Nothing is written yet: you'll see and edit the outline first.</span>
        </p>
        <div className="write-actions">
          {onCancel && <button type="button" className="ghost-button write-cancel" onClick={onCancel}>Cancel</button>}
          <button type="submit" className="primary-button" disabled={create.isPending}>
            {create.isPending && <Loader2 size={14} className="spin" />} Plan the outline
          </button>
        </div>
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
      {help && <p className="write-help">{help}</p>}
    </div>
  );
}
