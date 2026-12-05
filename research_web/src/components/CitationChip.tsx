import type { ReactNode } from "react";
import type { Citation } from "../api/types";
import { bareCitation, capitalize } from "../lib/format";

/** rank null: your uploaded PDF. `trigger`: the button clicked, so focus can go back to it when a viewer closes. */
export type OpenPaper = (rank: number | null, citation?: Citation, trigger?: HTMLElement | null) => void;

/** The small marker after a cited sentence (a number in Ask, the author label in a draft). Hovering or focusing
 *  it shows the quote; clicking opens the PDF viewer with the passage highlighted (or the text when there is no PDF). */
export function CitationChip({ citation, onOpen, children, label }: {
  citation: Citation; onOpen: OpenPaper; children: ReactNode; label: string;   // label: what a screen reader says
}) {
  return (
    <span className="cite-wrap">
      <button className={citation.uploaded ? "cite-num cite-num-pdf" : "cite-num"}
              onClick={(e) => onOpen(citation.rank ?? null, citation, e.currentTarget)}
              aria-label={`${label}${citation.uploaded ? " (your PDF)" : ""}`}>
        {children}{citation.uploaded && <span className="cite-pdf">PDF</span>}
      </button>
      <span className="cite-pop" role="tooltip">
        <span className="cite-pop-head">{bareCitation(citation.label)} · {capitalize(citation.section)}
          {citation.uploaded && <> · your PDF{citation.filename ? ` ${citation.filename}` : ""}</>}</span>
        <span className="cite-pop-quote">“{citation.quote}”</span>
        <span className="cite-pop-foot">{citation.uploaded ? "Click to see this passage highlighted in your PDF"
                                         : "Click to see this passage highlighted in the paper"}</span>
      </span>
    </span>
  );
}
