import { Component, lazy, Suspense, useState, type ComponentType, type ReactNode } from "react";
import { importOrReload } from "../../lib/newVersion";
import type { PdfPagesProps } from "./PdfPages";
import { PdfError, PdfSkeleton } from "./PdfStates";

// pdf.js (~1 MB with its worker) loads only when a PDF is first opened: React.lazy splits it into its own chunk.
// After a deploy an open tab asks for the OLD chunk, which is gone: importOrReload loads the new app once instead.
const importPages = importOrReload(() => import("./PdfPages"));
const makeLazy = () => lazy(importPages);

/** The PDF pages behind a lazy boundary: a skeleton while the viewer's code downloads, and a Retry if that
 *  download fails (a flaky network or a new deploy). A failed lazy import stays failed, so Retry makes a new one. */
export function LazyPdfPages(props: PdfPagesProps) {
  const [Pages, setPages] = useState<ComponentType<PdfPagesProps>>(makeLazy);
  const [attempt, setAttempt] = useState(0);
  const retry = () => { setPages(makeLazy); setAttempt((a) => a + 1); };
  return (
    <ChunkBoundary key={attempt} onRetry={retry} fallbackAction={props.fallbackAction}>
      <Suspense fallback={<PdfSkeleton />}>
        <Pages {...props} />
      </Suspense>
    </ChunkBoundary>
  );
}

class ChunkBoundary extends Component<{ children: ReactNode; onRetry: () => void; fallbackAction?: ReactNode },
                                      { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <PdfError message="The PDF viewer couldn't be loaded. Check your connection and try again." onRetry={this.props.onRetry}>
        {this.props.fallbackAction}
      </PdfError>
    );
  }
}
