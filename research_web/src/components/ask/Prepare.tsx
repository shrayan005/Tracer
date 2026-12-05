import { AlertTriangle, Check, Clock, FileText, Loader2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { isActive, useJob, useJobs, usePrepare } from "../../api/queries";
import type { JobInfo } from "../../api/types";
import { capitalize, formatSeconds } from "../../lib/format";
import { useNow } from "../../lib/useNow";
import { prepareProgress, type PrepareStage } from "./prepareProgress";

const STAGES: { id: PrepareStage; title: string }[] = [
  { id: "research", title: "Finish the research run" },
  { id: "split", title: "Split the papers into passages" },
  { id: "index", title: "Index the passages for search" },
  { id: "ready", title: "Ready for questions" },
];

/** Not prepared yet. Preparing is part of the RESEARCH RUN (after its results are saved) and continues by itself
 *  when the embedding limit or the run's time stops it, so this tab mostly just shows where it is. Only two cases
 *  ask anything of you: a topic researched before this existed (started once by itself), and giving up after all
 *  automatic tries (then "Try again"). Ask opens by itself when it is done (a finished job refreshes readiness). */
export function Prepare({ topicId, papers }: { topicId: number; papers: number }) {
  const prepare = usePrepare(topicId);
  const jobs = useJobs();
  const mine = (jobs.data ?? []).filter((j) => j.topic_id === topicId || j.params.topic_id === topicId);
  const running = mine.find(isActive);
  const lastIndex = mine.filter((j) => j.kind === "index").sort((a, b) => b.id - a.id)[0];
  const gaveUp = !running && !prepare.isPending && (lastIndex?.status === "failed" || !!prepare.error);
  const noText = !running && !prepare.isPending && lastIndex?.status === "done";   // finished, nothing to search
  const started = useRef<number | null>(null);                 // the topic it was started for (once per topic)
  const followed = useJob(running?.id ?? null).data;           // the running job, followed live (its progress lines)
  const job: JobInfo | undefined = running ? (followed?.id === running.id ? followed : running) : lastIndex;

  useEffect(() => {          // old topics only: nothing ran for this topic yet -> start once, by itself
    if (!jobs.isSuccess || running || lastIndex || started.current === topicId || prepare.isPending || prepare.error) return;
    started.current = topicId;
    prepare.mutate();
  }, [jobs.isSuccess, running, lastIndex, topicId, prepare]);

  const waitUntil = running?.kind === "index" && typeof running.params.not_before === "string"
    ? new Date(running.params.not_before) : null;
  const now = useNow(1000);
  const waiting = waitUntil !== null && waitUntil.getTime() > now;

  if (noText) {
    return (
      <div className="ask">
        <div className="ask-scroll">
          <div className="ask-column ask-prepare">
            <FileText size={20} className="ask-prepare-icon" aria-hidden />
            <h2 className="ask-intro-title">Nothing to ask yet</h2>
            <p className="ask-intro-text">
              None of this topic's {papers} papers has text that can be searched: no abstract and no full text.
              Add a PDF of your own and it is prepared for questions as soon as it is read.
            </p>
            <Link className="small-button ask-prepare-action" to={{ search: "?view=uploads" }}>Add a PDF</Link>
          </div>
        </div>
      </div>
    );
  }

  const messages = (job?.progress ?? []).map((p) => p.message);
  const progress = prepareProgress(messages, running?.kind ?? "index");
  const stages = STAGES.filter((s) => s.id !== "research" || (running && running.kind !== "index"));
  // failed or paused: both happen while indexing (the embedding service's limit, or the run's time)
  const at = stages.findIndex((s) => s.id === (gaveUp || waiting ? "index" : progress.stage));
  const startedAt = running ? Date.parse(running.started_at ?? running.created_at) : null;
  const elapsed = startedAt && !waiting ? Math.max(0, (now - startedAt) / 1000) : null;

  /** What the stage running now is doing, in one sentence with its live number. */
  const sentence = (id: PrepareStage): string => {
    if (gaveUp) return "Preparing stopped after several automatic tries.";
    if (waiting && waitUntil) {
      return `Paused: the embedding service's free limit was reached. It continues by itself at ${
        waitUntil.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.`;
    }
    if (!running) return "Starting…";
    if (running.status === "queued") return "Waiting for the worker to pick this up…";
    if (id === "research") return "The research run is still going. Preparing starts as soon as its results are saved.";
    if (id === "split") return "Splitting the papers' text into short passages…";
    if (id === "index") {
      if (progress.indexed !== null && progress.passages) {
        return `Indexed ${progress.indexed.toLocaleString()} of ${progress.passages.toLocaleString()} passages`
          + `${progress.papers ? ` from ${progress.papers} papers` : ""}.`;
      }
      return progress.passages ? `Indexing ${progress.passages.toLocaleString()} passages${progress.papers ? ` from ${progress.papers} papers` : ""}…`
                               : "Indexing the passages…";
    }
    return "Ready. Opening Ask…";
  };
  const share = progress.indexed !== null && progress.passages ? Math.min(1, progress.indexed / progress.passages) : null;

  return (
    <div className="ask">
      <div className="ask-scroll">
        <div className="ask-column ask-prepare">
          <h2 className="ask-intro-title">{gaveUp ? "Couldn't prepare the papers for questions" : "Getting the papers ready for questions"}</h2>
          <p className="ask-intro-text">
            Before you can ask, Tracer splits the text of this topic's {papers} papers into short passages and indexes
            them, so a question finds the right ones. It runs by itself after each research run and usually takes a few
            minutes. You can leave this page: Ask opens here once it is done.
          </p>

          <section className={gaveUp ? "ask-prep is-failed" : "ask-prep"} aria-label="Preparing for questions">
            <ol className="ask-stepper">
              {stages.map((s, i) => {
                const state = i < at ? "done" : i === at ? (gaveUp ? "failed" : "now") : "next";
                return (
                  <li key={s.id} className={`ask-stepper-step is-${state}`} aria-current={state === "now" ? "step" : undefined}>
                    <span className="ask-stepper-mark" aria-hidden>
                      {state === "done" ? <Check size={12} /> : state === "failed" ? <AlertTriangle size={12} />
                        : state === "now" ? (waiting ? <Clock size={12} /> : <Loader2 size={12} className="spin" />) : i + 1}
                    </span>
                    <span className="ask-stepper-title">{s.title}</span>
                  </li>
                );
              })}
            </ol>

            <div className="ask-prep-now" aria-live="polite">
              <p className="ask-prep-sentence">{sentence(stages[at]?.id ?? "split")}</p>
              {stages[at]?.id === "research" && messages.length > 0 && (
                <p className="ask-prep-sub">Now: {messages[messages.length - 1].replace(/\.{3}$/, "…")}</p>
              )}
              {share !== null && !gaveUp && (
                <div className="ask-prep-bar" role="progressbar" aria-label="Passages indexed"
                     aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)}>
                  <span style={{ width: `${Math.round(share * 100)}%` }} />
                </div>
              )}
              {gaveUp ? (
                <>
                  {(prepare.error?.message ?? lastIndex?.error) && (
                    <p className="ask-prep-error">{capitalize(prepare.error?.message ?? lastIndex?.error ?? "")}</p>
                  )}
                  <button className="primary-button" onClick={() => prepare.mutate()} disabled={prepare.isPending}>
                    Try again
                  </button>
                </>
              ) : (
                <p className="ask-prep-meta">
                  {elapsed !== null && <span>Running for {formatSeconds(elapsed)}</span>}
                  {running && running.kind !== "index" && (
                    <Link className="link-button" to={`/app/new?job=${running.id}`}>Follow the research run</Link>
                  )}
                </p>
              )}
            </div>

            {messages.length > 0 && (
              <details className="ask-prep-log">
                <summary>Details</summary>
                <ol>
                  {(job?.progress ?? []).map((p, i) => (
                    <li key={i}><time>{p.at.slice(11, 19)}</time> {p.message}</li>
                  ))}
                </ol>
              </details>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
