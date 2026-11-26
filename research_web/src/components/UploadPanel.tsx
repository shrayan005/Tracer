import { FileText, Upload, X } from "lucide-react";
import { Link } from "react-router-dom";
import type { Citation, UploadInfo } from "../api/types";
import { authorsShort, bareCitation, formatBytes } from "../lib/format";
import { CopyButton } from "./CopyButton";
import { QuotedPassage } from "./PaperPanel";

type Props = { topicId: number; upload: UploadInfo; onClose: () => void; highlight?: Citation | null };

/** One of YOUR uploaded PDFs in the side panel (like PaperPanel, without the research-only parts:
 *  an upload is not screened, scored or summarised, but Ask searches all of its text). */
export function UploadPanel({ topicId, upload: u, onClose, highlight }: Props) {
  const file = [u.filename, u.pages ? `${u.pages} page${u.pages === 1 ? "" : "s"}` : null, formatBytes(u.size_bytes)]
    .filter(Boolean).join(" · ");
  return (
    <article className="paper-panel">
      <div className="panel-head">
        <div className="pills">
          <span className="pill pill-brand">Your PDF</span>
          <span className="pill"><FileText size={12} /> Full text</span>
          {u.ocr && <span className="pill pill-warn"
                          title="This PDF was scanned: its text was recognised by OCR and may contain mistakes">Read with OCR</span>}
        </div>
        <button className="icon-button" onClick={onClose} aria-label="Close"><X size={16} /></button>
      </div>
      <h2>{u.title ?? u.filename ?? "Uploaded PDF"}</h2>
      <p className="muted meta">{authorsShort(u.authors ?? [])} · {u.venue ?? "—"} · {u.year ?? "—"}</p>
      <div className="chips">
        {u.label && <CopyButton text={bareCitation(u.label)} label="Citation" />}
        <Link className="chip" to={`/app/topics/${topicId}?view=uploads`}><Upload size={13} /> Manage in Uploads</Link>
      </div>

      {highlight && <QuotedPassage citation={highlight} />}

      <section>
        <h3>Abstract</h3>
        {u.abstract ? <p className="upload-abstract">{u.abstract.replace(/^#+\s*/gm, "")}</p>
                    : <p className="muted">No abstract was found in this PDF. Ask still searches all of its text.</p>}
      </section>
      <section>
        <h3>File</h3>
        <p className="muted">{file}</p>
        <p className="muted small">
          Your own paper: only you can see it. It isn't screened, rated or summarised like the research results,
          but answers in Ask use all of its text and cite it as {u.label ?? "this paper"}.
        </p>
      </section>
    </article>
  );
}
