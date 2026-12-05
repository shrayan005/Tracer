import { useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, Loader2 } from "lucide-react";
import { useEffect } from "react";
import { isActive, useJob } from "../../api/queries";
import type { DraftInfo } from "../../api/draftTypes";
import { draftEstimate, draftProgress, stageOf } from "../../lib/draft";
import { formatSeconds } from "../../lib/format";
import { useNow } from "../../lib/useNow";
import { JobSteps } from "../JobSteps";
import { useRefetchOnProgress } from "./useRefetchOnProgress";

const TITLES = { outline: "Planning the outline", write: "Writing the draft", revise: "Revising a section" } as const;
// a phase while it runs, as the start of a sentence ("Writing sections · 5–6 of 9: …")
const DOING: Record<string, string> = {
  "Ask the papers questions": "Asking the papers questions", "Plan the outline": "Planning the outline",
  "Find passages": "Finding passages for each section", "Write sections": "Writing sections",
  "Check & polish": "Checking and polishing", "Rewrite the section": "Rewriting the section", "Check it again": "Checking it again",
};

/** Outlining, writing or revising, as the progress principle asks: the phases as a small stepper, what is
 *  happening now in one sentence (with the section numbers), sections written so far, time so far and the usual
 *  time, and the job's raw step log behind "Details". When the job ends, the draft is fetched again and the tab
 *  moves on. */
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

  const now = useNow(1000);
  const started = job.data?.started_at ?? job.data?.created_at;
  const elapsed = started && !queued ? formatSeconds(Math.max(0, (now - Date.parse(started)) / 1000)) : null;
  // the code's own estimate (draftEstimate): writing is the quick path; a deep outline is the long one
  const usual = stage === "write" ? draftEstimate(draft.brief.length ?? "medium", "quick").time
    : stage === "outline" && deep ? draftEstimate(draft.brief.length ?? "medium", "deep").time : null;
  const total = draft.outline?.sections.length ?? 0;
  const written = (draft.sections ?? []).length;
  const phase = progress.phases[Math.min(progress.current, progress.phases.length - 1)];

  return (
    <section className="write-card write-progress" aria-live="polite" aria-labelledby={`progress-${draft.id}`}>
      <div className="wp-head">
        <h2 className="write-h2" id={`progress-${draft.id}`}>{TITLES[stage]}</h2>
        <span className="spacer" />
        {elapsed && <span className="wp-time">{elapsed}{usual ? <span className="wp-usual"> · usually {usual}</span> : null}</span>}
      </div>

      {progress.phases.length > 1 && (
        <ol className="plain wp-phases" aria-label="Phases">
          {progress.phases.map((p, i) => {
            const state = queued ? "todo" : i < progress.current ? "done" : i === progress.current ? "current" : "todo";
            return (
              <li key={p} className={`wp-phase ${state}`}>
                <span className="wp-phase-dot" aria-hidden>{state === "done" ? <Check size={11} strokeWidth={2.5} /> : null}</span>
                {p}
              </li>
            );
          })}
        </ol>
      )}

      <p className="wp-now">
        <Loader2 size={15} className="spin" />
        <span>{queued ? "Waiting for the worker to start…"
          : <><strong>{DOING[phase] ?? phase}</strong>{progress.detail ? <span className="wp-detail"> · {progress.detail}</span> : "…"}</>}</span>
      </p>

      <div className="progress-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100}
           aria-valuenow={Math.round(progress.fraction * 100)} aria-label="Progress">
        <span style={{ width: `${Math.max(4, progress.fraction * 100)}%` }} />
      </div>

      <p className="wp-facts">
        {stage === "write" && total > 0 && <span><strong>{written} of {total}</strong> sections written</span>}
        <span>
          {stage === "write" ? "Each section is written from its own passages, then every quote and number is checked against the paper."
            : stage === "revise" ? "The section is rewritten from its passages as you asked, then its quotes and numbers are checked again."
            : deep ? "The papers are asked questions from several viewpoints, then the outline is planned from the answers."
            : "The outline is planned from the papers."}
          {" "}You can leave this page: it keeps going.
        </span>
      </p>

      {job.data && (
        <details className="write-log">
          <summary>Details <ChevronDown size={13} /></summary>
          <JobSteps job={job.data} />
        </details>
      )}
    </section>
  );
}
