import { useQueryClient } from "@tanstack/react-query";
import { Check, Loader2 } from "lucide-react";
import { useEffect } from "react";
import { isActive, useJob } from "../../api/queries";
import type { DraftInfo } from "../../api/draftTypes";
import { draftProgress, stageOf } from "../../lib/draft";
import { JobSteps } from "../JobSteps";
import { useRefetchOnProgress } from "./useRefetchOnProgress";

const TITLES = { outline: "Planning the outline…", write: "Writing your draft…", revise: "Revising a section…" } as const;

/** Outlining, writing or revising: a progress bar and the few big phases, read from the job's live messages; the
 *  full step log stays one click away. When the job ends, the draft is fetched again and the tab moves on. */
export function DraftProgress({ draft }: { draft: DraftInfo }) {
  const job = useJob(draft.job_id ?? null);
  const client = useQueryClient();
  const finished = !!job.data && !isActive(job.data);
  useEffect(() => {
    if (!finished) return;
    client.invalidateQueries({ queryKey: ["draft", draft.id] });
    client.invalidateQueries({ queryKey: ["drafts", draft.topic_id] });
  }, [finished, draft.id, draft.topic_id, client]);

  const stage = stageOf(draft.status);
  const deep = draft.brief.depth === "deep";
  const queued = !job.data || job.data.status === "queued";
  const messages = (job.data?.progress ?? []).map((p) => p.message);
  const progress = draftProgress(messages, stage, deep);
  // sections are saved as soon as they are checked: show them under this panel as they come
  useRefetchOnProgress(draft.id, messages.length, stage !== "outline" && !finished);

  return (
    <div className="doc-card write-progress" aria-live="polite">
      <h2 className="write-h2">{TITLES[stage]}</h2>
      <p className="muted small write-lede">
        {stage === "write" ? "Each section is written from its own passages; then code checks every quote and number."
          : stage === "revise" ? "The section is rewritten from its passages as you asked; then code checks every quote and number again."
          : deep ? "The papers are asked questions from several viewpoints, then the outline is planned from the answers."
          : "The outline is planned from the papers."}
        {" "}You can leave this page: it keeps going.
      </p>

      <div className="progress-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100}
           aria-valuenow={Math.round(progress.fraction * 100)} aria-label="Progress">
        <span style={{ width: `${Math.max(4, progress.fraction * 100)}%` }} />
      </div>

      <ol className="plain write-phases">
        {queued && <li className="current"><Loader2 size={14} className="spin" /> Waiting for the worker to start…</li>}
        {!queued && progress.phases.map((phase, i) => {
          const state = i < progress.current ? "done" : i === progress.current ? "current" : "todo";
          return (
            <li key={phase} className={state}>
              {state === "done" ? <Check size={14} /> : state === "current" ? <Loader2 size={14} className="spin" />
                : <span className="phase-dot" aria-hidden />}
              <span>{phase}{state === "current" && progress.detail ? <span className="muted"> · {progress.detail}</span> : null}</span>
            </li>
          );
        })}
      </ol>

      {job.data && (
        <details className="write-log">
          <summary className="muted small">Show every step</summary>
          <JobSteps job={job.data} />
        </details>
      )}
    </div>
  );
}
