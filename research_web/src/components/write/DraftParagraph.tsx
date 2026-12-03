import { AlertTriangle } from "lucide-react";
import { useState } from "react";
import type { DraftPart } from "../../api/draftTypes";
import { UNCLEAR_NOTE } from "../../lib/draft";
import { bareCitation } from "../../lib/format";
import { CitationChip, type OpenPaper } from "../CitationChip";

/** A section's sentences as one paragraph. ⚠ opens the flags of that sentence in place (and shows them on hover);
 *  hovering a sentence whose quote the local support check could not confirm shows a soft note (not
 *  a failed check: the quote and numbers passed). */
export function DraftParagraph({ parts, onOpen }: { parts: DraftPart[]; onOpen: OpenPaper }) {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const toggle = (i: number) => setOpen((o) => { const n = new Set(o); if (n.has(i)) n.delete(i); else n.add(i); return n; });
  return (
    <p className="draft-text">
      {parts.map((p, i) => {
        const flags = p.flags ?? [];
        return (
          <span key={i} className={flags.length ? "flagged" : undefined}>
            {/* "unclear" gets only a hover note, no underline: the local model says "unclear" for about half of
                good, code-checked sentences (measured 3 Dec), so a visible mark would cover half the draft */}
            {p.support === "unclear" ? <span title={UNCLEAR_NOTE}>{p.text}</span> : p.text}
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
