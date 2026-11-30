import type { ReactNode } from "react";
import type { Citation } from "../api/types";

export type OpenPaper = (rank: number | null, citation?: Citation) => void;   // rank null: your uploaded PDF

/** The small marker after a cited sentence (a number in Ask, the author label in a draft). Hovering or focusing
 *  it shows the quote; clicking opens the paper (or your PDF) with the passage highlighted. */
export function CitationChip({ citation, onOpen, children, label }: {
  citation: Citation; onOpen: OpenPaper; children: ReactNode; label: string;   // label: what a screen reader says
}) {
  return (
    <span className="cite-wrap">
      <button className={citation.uploaded ? "cite-num cite-num-pdf" : "cite-num"}
              onClick={() => onOpen(citation.rank ?? null, citation)}
              aria-label={`${label}${citation.uploaded ? " (your PDF)" : ""}`}>
        {children}{citation.uploaded && <span className="cite-pdf">PDF</span>}
      </button>
      <span className="cite-pop" role="tooltip">
        <span className="cite-pop-head">{citation.label} · {citation.section}
          {citation.uploaded && <> · your PDF{citation.filename ? ` ${citation.filename}` : ""}</>}</span>
        <span className="cite-pop-quote">“{citation.quote}”</span>
        <span className="cite-pop-foot">{citation.uploaded ? "Click to open your PDF with this passage highlighted"
                                         : "Click to open the paper with this passage highlighted"}</span>
      </span>
    </span>
  );
}
