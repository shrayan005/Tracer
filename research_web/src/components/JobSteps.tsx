import { Check, CircleAlert, Loader2, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { JobInfo } from "../api/types";
import { jobTitle } from "../lib/format";
import { clock, formatElapsed, humanize, STAGES, type Entry, type StageState } from "../lib/progress";
import { isActive } from "../lib/status";
import { JobDetailsPanel } from "./JobDetailsPanel";
import "../styles/progress.css";

/** Every step of a job, as it happened: one plain line per message, with its time since the start; the last one
 *  spins while the job runs. Used as the "every step" log of drafts (DraftProgress) and of other jobs. */
export function JobSteps({ job, title = true }: { job: JobInfo; title?: boolean }) {
  const running = isActive(job);
  const steps = job.progress ?? [];
  const start = Date.parse(job.started_at ?? job.created_at);
  return (
    <div className="job-steps">
      {title && <p className="job-steps-title">{jobTitle(job)}</p>}
      <ol className="log">
        {job.status === "queued" && (
          <li className="log-line current"><span className="log-time" /><Loader2 size={14} className="spin log-icon" />
            <span className="log-text">Waiting for a free worker…</span></li>
        )}
        {steps.map((s, i) => {
          const current = running && i === steps.length - 1;
          const line = humanize(s.message);
          return (
            <li key={i} className={current ? "log-line current" : "log-line"}>
              <span className="log-time" title={new Date(s.at).toLocaleTimeString()}>
                {clock(Math.max(0, Math.round((Date.parse(s.at) - start) / 1000)))}
              </span>
              {current ? <Loader2 size={14} className="spin log-icon" /> : <Check size={14} className="log-icon" />}
              <span className="log-text">{line.text}{line.detail && <span className="log-detail">{line.detail}</span>}</span>
            </li>
          );
        })}
        {job.status === "failed" && (
          <li className="log-line failed"><span className="log-time" /><CircleAlert size={14} className="log-icon" />
            <span className="log-text">{job.error}</span></li>
        )}
      </ol>
      <p className="job-meta">
        {statusText(job)} · <Elapsed job={job} />
        {job.tokens ? ` · ${job.tokens.toLocaleString()} tokens` : ""}
      </p>
      <JobDetailsPanel job={job} />
    </div>
  );
}

function statusText(job: JobInfo) {
  return { queued: "Queued", running: "Running", done: "Done", failed: "Failed" }[job.status];
}

/** The clock, ticking every second while `live` (a finished job's times are fixed). */
export function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [live]);
  return now;
}

/** Seconds since the start (or, while queued, since it was asked for); fixed once finished. */
export function elapsedSeconds(job: JobInfo, now: number): number {
  const start = job.status === "queued" ? job.created_at : (job.started_at ?? job.created_at);
  const end = job.finished_at ? Date.parse(job.finished_at) : now;
  return Math.max(0, Math.round((end - Date.parse(start)) / 1000));
}

function Elapsed({ job }: { job: JobInfo }) {
  const now = useNow(!job.finished_at);
  return <>{formatElapsed(elapsedSeconds(job, now))}</>;
}

const STATE_TEXT: Record<StageState, string> = { done: "done", current: "in progress", todo: "not started", failed: "failed" };

/** The five stages of a research run in a row: done (tick), current (spinner), upcoming (number), failed (cross).
 *  `facts` puts a short number under a stage ("330 papers"). */
export function StageStepper({ states, facts = [] }: { states: StageState[]; facts?: (string | undefined)[] }) {
  return (
    <ol className="stepper" aria-label="Stages of the run">
      {STAGES.map((s, i) => {
        const state = states[i] ?? "todo";
        return (
          <li key={s.key} className={`stepper-step is-${state}`} aria-current={state === "current" ? "step" : undefined}>
            <span className="stepper-dot" aria-hidden>
              {state === "done" ? <Check size={13} strokeWidth={2.5} />
                : state === "failed" ? <X size={13} strokeWidth={2.5} />
                : state === "current" ? <Loader2 size={13} className="spin" strokeWidth={2.5} /> : i + 1}
            </span>
            <span className="stepper-label">{s.label}<span className="sr-only">: {STATE_TEXT[state]}</span></span>
            {facts[i] && <span className="stepper-fact">{facts[i]}</span>}
          </li>
        );
      })}
    </ol>
  );
}

/** A research run's log in plain words, grouped under its stages. */
export function RunLog({ log, running, failed }: { log: Entry[]; running: boolean; failed?: string | null }) {
  const groups: { stage: string; lines: Entry[] }[] = [];
  for (const e of log) {
    const label = STAGES.find((s) => s.key === e.stage)?.label ?? "Start";
    const last = groups.at(-1);
    if (last?.stage === label) last.lines.push(e);
    else groups.push({ stage: label, lines: [e] });
  }
  if (!log.length && !failed) return <p className="muted small">Nothing logged yet.</p>;
  return (
    <div className="run-log">
      {groups.map((g, gi) => (
        <section key={gi} className="run-log-group">
          <h4>{g.stage}</h4>
          <ol className="log">
            {g.lines.map((e, i) => {
              const current = running && gi === groups.length - 1 && i === g.lines.length - 1;
              return (
                <li key={i} className={current ? "log-line current" : "log-line"}>
                  <span className="log-time" title={new Date(e.at).toLocaleTimeString()}>{clock(e.offsetS)}</span>
                  <span className="log-text">{e.text}{e.detail && <span className="log-detail">{e.detail}</span>}</span>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
      {failed && <p className="log-failed"><CircleAlert size={14} /> {failed}</p>}
    </div>
  );
}
