import { AlertTriangle } from "lucide-react";
import { useState } from "react";
import type { DraftPart } from "../../api/draftTypes";
import { IDEA_NOTE, sentenceEnd, UNCLEAR_NOTE } from "../../lib/draft";
import { CitationChip, type OpenPaper } from "../CitationChip";

/** A section's sentences as one paragraph, cited the way a paper is: "… to manage it (Chuesh et al., 2025)." The
 *  author-year marker goes before the full stop, as quiet brand-coloured text that opens the passage. ⚠ opens the
 *  flags of that sentence in place (and shows them on hover); a sentence whose quote the local support check could
 *  not confirm gets a hover note, and a dotted underline only when "Mark unclear" is on in the check summary.
 *  A full draft's idea (the writer's own reasoning, no citation) is set apart in a quieter colour, with a note. */
export function DraftParagraph({ parts, onOpen }: { parts: DraftPart[]; onOpen: OpenPaper }) {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const toggle = (i: number) => setOpen((o) => { const n = new Set(o); if (n.has(i)) n.delete(i); else n.add(i); return n; });
  return (
    <p className="draft-text">
      {parts.map((p, i) => {
        const flags = p.flags ?? [];
        const citation = p.kind !== "transition" ? p.citation : null;
        const [body, end] = citation ? sentenceEnd(p.text) : [p.text, ""];
        // "unclear" is not marked by default: the local model says "unclear" for about half of good, code-checked
        // sentences (measured 3 Dec), so a visible mark would cover half the draft; the summary can switch it on
        const unclear = p.support === "unclear";
        const idea = p.kind === "idea";
        return (
          <span key={i} className={flags.length ? "flagged" : undefined}>
            {idea ? <span className="draft-idea" title={IDEA_NOTE}>{body}</span>
              : unclear ? <span className="draft-unclear" title={UNCLEAR_NOTE}>{body}</span> : body}
            {citation ? (
              <>
                {" "}
                <span className="cite-tail">
                  <CitationChip citation={citation} onOpen={onOpen} label={`Source: ${citation.label}`}>
                    {citation.label}
                  </CitationChip>{end}
                </span>
              </>
            ) : end}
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
