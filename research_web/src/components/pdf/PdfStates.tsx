import { AlertTriangle, RotateCw } from "lucide-react";
import type { ReactNode } from "react";
import { Skeleton } from "../Skeleton";

/** A page-shaped placeholder while the PDF (or the viewer itself) loads: the panel keeps its shape. */
export function PdfSkeleton({ inline = false }: { inline?: boolean }) {
  return (
    <div className={inline ? "pdf-skeleton pdf-skeleton-inline" : "pdf-skeleton"} aria-busy="true" aria-label="Loading the PDF">
      <div className="pdf-skeleton-page">
        <Skeleton width="62%" height={14} />
        <Skeleton width="38%" height={10} />
        <span className="pdf-skeleton-gap" />
        {[92, 97, 88, 95, 71, 0, 94, 90, 96, 83, 60].map((w, i) =>
          w ? <Skeleton key={i} width={`${w}%`} height={8} /> : <span key={i} className="pdf-skeleton-gap" />)}
      </div>
    </div>
  );
}

/** Something failed: say what, and offer a way on (Retry, and whatever else the caller adds). Never a dead end. */
export function PdfError({ message, onRetry, children }: { message: string; onRetry?: () => void; children?: ReactNode }) {
  return (
    <div className="pdf-state" role="alert">
      <AlertTriangle size={20} className="pdf-state-icon" />
      <p>{message}</p>
      <div className="pdf-state-actions">
        {onRetry && <button type="button" className="primary-button" onClick={onRetry}><RotateCw size={14} /> Try again</button>}
        {children}
      </div>
    </div>
  );
}
