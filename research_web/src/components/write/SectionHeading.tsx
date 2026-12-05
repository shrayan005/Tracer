import { ChevronDown, Loader2, PenLine } from "lucide-react";
import { useId, useState } from "react";
import { useReviseSection } from "../../api/queries";
import type { DraftSection, ReviseInstruction } from "../../api/draftTypes";
import { customProblem, isChecking, REVISE_CUSTOM_MAX, REVISE_OPTIONS, reviseBody } from "../../lib/draft";
import { Menu } from "../Menu";
import { ActionError } from "./ActionError";

type Props = {
  draftId: number;
  section: DraftSection;
  revise: "off" | "ready" | "busy";       // off: still being written; busy: a job is working on the draft
};

/** A section's heading, with "checking…" while it may still change, and (on a done draft) a "Revise" menu:
 *  Expand / Simplify / Shorten / More technical / Custom… (a short instruction of your own). On screens with a
 *  mouse the menu shows when the section is hovered or has focus, so the page reads like a document. */
export function SectionHeading({ draftId, section, revise }: Props) {
  const mutation = useReviseSection(draftId);
  const [custom, setCustom] = useState<string | null>(null);   // null: the custom box is closed
  const send = (instruction: ReviseInstruction, text = "") =>
    mutation.mutate({ key: section.key, body: reviseBody(instruction, text) }, { onSuccess: () => setCustom(null) });
  const busy = revise === "busy" || mutation.isPending;
  // this section's revise was sent and the job is still running: say so next to its heading
  const revisingHere = revise === "busy" && mutation.isSuccess;

  return (
    <>
      <div className="draft-section-head">
        <h3>{section.heading}</h3>
        {isChecking(section) && <span className="draft-checking"><Loader2 size={11} className="spin" /> checking…</span>}
        {revisingHere && <span className="draft-checking"><Loader2 size={11} className="spin" /> revising…</span>}
        {revise !== "off" && (busy
          ? <button type="button" className="ghost-button draft-revise-trigger" disabled><PenLine size={13} /> Revise</button>
          : <Menu title={`Revise “${section.heading}”`} className="ghost-button draft-revise-trigger" align="right"
                  items={[
                    ...REVISE_OPTIONS.map((o) => ({ label: o.label, hint: o.hint, onSelect: () => send(o.value) })),
                    "divider" as const,
                    { label: "Custom…", hint: "say how", onSelect: () => setCustom("") },
                  ]}>
              <PenLine size={13} /> Revise <ChevronDown size={12} />
            </Menu>)}
      </div>
      {custom !== null && revise !== "off" && (
        <CustomRevise value={custom} onChange={setCustom} busy={busy}
                      onSend={() => send("custom", custom)} onCancel={() => { setCustom(null); mutation.reset(); }} />
      )}
      <ActionError error={mutation.error} />
    </>
  );
}

/** "Custom…": what to change, in your own words (at most 300 characters, as the backend allows). */
function CustomRevise({ value, onChange, busy, onSend, onCancel }: {
  value: string; onChange: (v: string) => void; busy: boolean; onSend: () => void; onCancel: () => void;
}) {
  const id = useId();
  const problem = customProblem(value);
  return (
    <form className="draft-revise" onSubmit={(e) => { e.preventDefault(); if (!problem && !busy) onSend(); }}>
      <label className="write-label" htmlFor={id}>How should this section change?</label>
      <textarea id={id} className="input write-focus" rows={2} maxLength={REVISE_CUSTOM_MAX} value={value} autoFocus
                onChange={(e) => onChange(e.target.value)}
                placeholder="e.g. “compare the two dosing studies more directly”" />
      <div className="write-actions">
        <button type="submit" className="primary-button" disabled={!!problem || busy}>
          {busy && <Loader2 size={14} className="spin" />} Revise
        </button>
        <button type="button" className="ghost-button" onClick={onCancel}>Cancel</button>
        <span className="spacer" />
        <span className="write-count">{value.length}/{REVISE_CUSTOM_MAX}</span>
      </div>
    </form>
  );
}
