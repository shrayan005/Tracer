import { AlertTriangle, FileText, Loader2, RotateCw, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useJobs, useRemoveUpload, useRetryJob, useUploadPdf, useUploads } from "../api/queries";
import type { UploadInfo } from "../api/types";
import { formatBytes, pdfProblem, UPLOAD_MAX_MB } from "../lib/format";
import { isActive } from "../lib/status";
import { SkeletonRows } from "./Skeleton";

/** The topic's own PDFs: drop or choose files, follow each one being read, retry or remove it.
 *  A ready PDF is searched by the Ask tab like the topic's other papers (only you can see it). */
export function UploadsView({ topicId }: { topicId: number }) {
  const uploads = useUploads(topicId);
  const upload = useUploadPdf(topicId);
  // the latest step of each upload's job, from the job list, which the topic page's ONE uploads stream keeps
  // current (useUploads with follow): no stream per row, so many uploads can't use up the browser's few
  // connections to the server
  const jobs = useJobs();
  const stepOf = new Map((jobs.data ?? []).map((j) => [j.id, j.progress?.at(-1)?.message]));
  const [problems, setProblems] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [sending, setSending] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const send = async (files: File[]) => {
    const found: string[] = [];
    for (const file of files) {                                   // one at a time: each becomes its own job
      const problem = pdfProblem(file);
      if (problem) { found.push(problem); continue; }
      setSending(file.name);
      try {
        await upload.mutateAsync(file);
      } catch (e) {
        found.push(`${file.name}: ${(e as Error).message}`);
      }
    }
    setSending(null);
    setProblems(found);
  };

  return (
    <div className="uploads">
      <div className={dragging ? "dropzone dragging" : "dropzone"} role="button" tabIndex={0}
           aria-label="Upload PDFs: drop files here or press Enter to choose"
           onClick={() => input.current?.click()}
           onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.current?.click(); } }}
           onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
           onDragLeave={() => setDragging(false)}
           onDrop={(e) => { e.preventDefault(); setDragging(false); void send([...e.dataTransfer.files]); }}>
        <Upload size={22} />
        <span><strong>Drop PDFs here</strong> or <span className="link">choose files</span></span>
        <span className="muted">
          Your own papers, up to {UPLOAD_MAX_MB} MB each. Only you can see them, and the Ask tab answers from
          them too. Scanned PDFs are read with OCR, which takes longer.
        </span>
        <input ref={input} type="file" accept="application/pdf,.pdf" multiple hidden
               onChange={(e) => { void send([...(e.target.files ?? [])]); e.target.value = ""; }} />
      </div>

      {sending && <p className="upload-status"><Loader2 size={14} className="spin" /> Uploading {sending}…</p>}
      {problems.map((p) => (
        <div key={p} className="notice notice-error" role="alert"><AlertTriangle size={16} /><span>{p}</span></div>
      ))}

      {uploads.isPending && <SkeletonRows rows={3} columns={2} />}
      {uploads.error && <p className="error">{uploads.error.message}</p>}
      {uploads.data && !uploads.data.length && !sending && (
        <p className="muted" style={{ textAlign: "center" }}>No PDFs uploaded to this topic yet.</p>
      )}
      {!!uploads.data?.length && (
        <ul className="plain upload-list">
          {uploads.data.map((u) => <UploadRow key={u.document_id} topicId={topicId} upload={u} step={stepOf.get(u.job_id)} />)}
        </ul>
      )}
    </div>
  );
}

function UploadRow({ topicId, upload: u, step }: { topicId: number; upload: UploadInfo; step?: string }) {
  const remove = useRemoveUpload(topicId);
  const retry = useRetryJob();
  const active = isActive(u);
  const navigate = useNavigate();
  const name = u.filename ?? "Uploaded PDF";
  const meta = [
    u.rank ? `paper #${u.rank}` : null,
    u.status === "ready" ? u.label : null,
    u.venue,
    u.title ? name : null,
    u.pages ? `${u.pages} page${u.pages === 1 ? "" : "s"}` : null,
    formatBytes(u.size_bytes),
  ].filter(Boolean).join(" · ");

  const confirmRemove = () => {
    if (window.confirm(`Remove “${u.title ?? name}” from this topic? Earlier answers keep their quotes.`)) {
      remove.mutate(u.document_id);
    }
  };

  return (
    <li className="upload-row">
      {active ? <Loader2 size={18} className="spin" /> : u.status === "failed" ? <AlertTriangle size={18} /> : <FileText size={18} />}
      <div className="upload-main">
        <span className="upload-title">
          {u.status === "ready" && u.paper_id
            ? <button className="link-button" onClick={() => navigate(u.rank
                ? `/app/topics/${topicId}/papers/${u.rank}` : `/app/topics/${topicId}/uploads/${u.paper_id}?view=uploads`)}>
                {u.title ?? name}
              </button>
            : (u.title ?? name)}
          {u.ocr && <span className="pill pill-warn pill-inline"
                          title="This PDF was scanned: its text was recognised by OCR and may contain mistakes">read with OCR</span>}
        </span>
        <span className="upload-meta">{meta}</span>
        {active && (
          <span className="upload-status">
            {u.status === "queued" ? "Waiting for the worker…" : (step ?? "Reading…")}
          </span>
        )}
        {u.status === "failed" && (
          <span className="upload-error"><AlertTriangle size={13} /><span>{u.error ?? "Reading this PDF failed."}</span></span>
        )}
        {(remove.error || retry.error) && (
          <span className="error-inline">{(remove.error ?? retry.error)?.message}</span>
        )}
      </div>
      <div className="upload-actions">
        {u.status === "failed" && (
          <button className="small-button" disabled={retry.isPending} onClick={() => retry.mutate(u.job_id)}>
            <RotateCw size={13} /> Retry
          </button>
        )}
        {!active && (
          <button className="ghost-button" aria-label={`Remove ${name}`} title="Remove from this topic"
                  disabled={remove.isPending} onClick={confirmRemove}>
            <Trash2 size={14} />
          </button>
        )}
      </div>
    </li>
  );
}
