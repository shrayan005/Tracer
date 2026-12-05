import { ArrowRight, Check, ChevronRight, CircleAlert, Clock, Loader2, Plus, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useOutletContext, useSearchParams } from "react-router-dom";
import { isActive, useJob, useJobs, useRetryJob, useStartResearch, useUsage } from "../api/queries";
import type { JobInfo } from "../api/types";
import { Composer } from "../components/Composer";
import { ErrorNotice } from "../components/ErrorNotice";
import { JobDetailsPanel } from "../components/JobDetailsPanel";
import { elapsedSeconds, JobSteps, RunLog, StageStepper, useNow } from "../components/JobSteps";
import { jobTitle } from "../lib/format";
import { COUNTS, estimateFor, formatElapsed, readRun, STAGES, type Counts, type PaperCount, type Run } from "../lib/progress";
import type { LayoutContext } from "../layout/AppLayout";
import { PageHeader } from "../layout/PageHeader";
import "../styles/progress.css";

const MIN = 3, MAX = 300;

/** Start a research, and follow a run (?job=ID): the page itself becomes the run's progress. */
export function NewResearchPage() {
  const [search] = useSearchParams();
  const jobId = search.get("job") ? Number(search.get("job")) : null;
  const job = useJob(jobId);
  const { setPanel } = useOutletContext<LayoutContext>();

  useEffect(() => setPanel(null), [setPanel]);          // no side panel here: the progress has the whole page
  useOpenTopicWhenDone(job.data);

  if (!jobId) return <StartForm />;
  return (
    <>
      <PageHeader title="Research run"
                  actions={<Link to="/app/new" className="icon-button" title="New research" aria-label="New research"><Plus size={18} /></Link>} />
      <div className="main-body">
        <div className="run">
          {job.isPending && <p className="muted run-loading"><Loader2 size={15} className="spin" /> Loading the run…</p>}
          {job.error && <ErrorNotice error={job.error} />}
          {job.data && (job.data.kind === "research" ? <RunProgress job={job.data} /> : <OtherJob job={job.data} />)}
        </div>
      </div>
    </>
  );
}

const EXAMPLES = [
  "Creatine supplementation in older adults",
  "Caffeine and endurance performance",
  "Sleep deprivation and memory",
  "Intermittent fasting and weight loss",
];

/** A plain form: what to research, how many papers, then what happens and how long it takes. */
function StartForm() {
  const [topic, setTopic] = useState("");
  const [papers, setPapers] = useState<PaperCount>(10);
  const chosen = estimateFor(papers);
  const start = useStartResearch();
  const usage = useUsage();
  const jobs = useJobs();
  const navigate = useNavigate();
  const box = useRef<HTMLTextAreaElement>(null);
  const running = (jobs.data ?? []).find((j) => j.kind === "research" && isActive(j));
  const text = topic.trim();
  const canStart = text.length >= MIN && !start.isPending && !running;

  const submit = () => {
    if (!canStart) return;
    start.mutate({ topic: text, papers }, { onSuccess: (job) => navigate(`/app/new?job=${job.id}`) });
  };
  const pick = useCallback((example: string) => {            // an example fills the box; you can still edit it
    setTopic(example.toLowerCase());
    box.current?.focus();
  }, []);
  const left = usage.data?.remaining ?? null;
  const low = left !== null && usage.data !== undefined && left < usage.data.daily_budget * 0.1;

  return (
    <>
      <PageHeader title="New research" />
      <div className="main-body">
        <div className="nr">
          <h1 className="nr-title">Start a research topic</h1>
          <p className="nr-lede">Describe what you want to know. Tracer searches the academic databases, screens the
            abstracts, reads the most relevant papers and reports what they found, with every claim linked to its paper.</p>

          {running && (
            <div className="notice nr-running">
              <Loader2 size={15} className="spin" />
              <span>A research is running: <strong>{jobTitle(running)}</strong>. One runs at a time.</span>
              <Link className="notice-link" to={`/app/new?job=${running.id}`}>Follow it <ArrowRight size={13} /></Link>
            </div>
          )}

          <div className="nr-box">
            <Composer value={topic} onChange={setTopic} onSubmit={submit} canSubmit={canStart} busy={start.isPending}
                      submitLabel="Start research" maxLength={MAX} autoFocus inputRef={box} ariaLabel="Research topic"
                      placeholder="e.g. effect of caffeine on endurance performance in trained cyclists" />
            <div className="nr-options">
              <div className="nr-count">
                <span className="nr-count-label" id="nr-count-label">Papers to read</span>
                <div className="segmented" role="radiogroup" aria-labelledby="nr-count-label">
                  {COUNTS.map((c) => (
                    <button key={c.n} type="button" role="radio" aria-checked={c.n === papers}
                            className={c.n === papers ? "seg active" : "seg"} onClick={() => setPapers(c.n)}>{c.n}</button>
                  ))}
                </div>
              </div>
              <span className="nr-estimate"><Clock size={13} /> about {chosen.time} · {chosen.tokens} tokens</span>
              <button type="button" className="primary-button nr-submit" disabled={!canStart} onClick={submit}>
                {start.isPending ? <Loader2 size={15} className="spin" /> : null} Start research
              </button>
            </div>
          </div>
          {start.error && <StartError error={start.error} runningId={running?.id} />}
          <p className={low ? "nr-hint warn" : "nr-hint"}>
            Enter to start · Shift+Enter for a new line
            {topic.length > MAX - 30 && ` · ${topic.length}/${MAX} characters`}
            {usage.data && left !== null
              && ` · ${left.toLocaleString()} of ${usage.data.daily_budget.toLocaleString()} tokens left today`}
          </p>

          <section className="nr-section" aria-labelledby="nr-examples">
            <h2 className="nr-eyebrow" id="nr-examples">Examples</h2>
            <div className="nr-chips">
              {EXAMPLES.map((e) => (
                <button key={e} type="button" className="nr-chip" onClick={() => pick(e)}>{e}</button>
              ))}
            </div>
          </section>

          <section className="nr-section" aria-labelledby="nr-how">
            <h2 className="nr-eyebrow" id="nr-how">What happens</h2>
            <ol className="nr-strip">
              {STAGES.map((s, i) => (
                <li key={s.key}>
                  <span className="nr-strip-num" aria-hidden>{i + 1}</span>
                  <strong>{s.label}</strong>
                  <span>{s.what}</span>
                </li>
              ))}
            </ol>
            <p className="nr-after">
              About {chosen.time} for {papers} papers. You can leave this page: the run keeps going and shows under
              Runs in the sidebar. Afterwards the papers are prepared so you can ask them questions.
            </p>
          </section>
        </div>
      </div>
    </>
  );
}

/** 429: "budget used up: resets at 00:00 UTC"; 409: a research is already running (with a link to it). */
function StartError({ error, runningId }: { error: Error; runningId?: number }) {
  return <ErrorNotice inline error={error} conflictAction={runningId
    ? <Link className="link-button" to={`/app/new?job=${runningId}`}>Follow it</Link> : undefined} />;
}

// ---------- a run ----------

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const when = (iso: string) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** A short number under each stage of the stepper, once the messages have it. */
function stageFacts(run: Run, done: boolean): (string | undefined)[] {
  const c = run.counts;
  return [
    c.planned != null ? `${c.planned} queries` : undefined,
    c.found != null ? `${c.found} papers` : c.sofar != null ? `${c.sofar} so far` : undefined,
    c.screened ? `${c.screened} screened` : undefined,
    c.selected != null ? `${c.selected} papers${c.fullText != null ? ` · ${c.fullText} full text` : ""}` : undefined,
    run.ready ? "Ready for questions" : done ? "Saved" : undefined,
  ];
}

/** The funnel from search to selection: the tiles are always there, filled in as the run gets to them. */
function funnel(c: Counts): { label: string; hint: string; value?: number }[] {
  return [
    { label: "Found", hint: c.found == null && c.sofar != null ? "so far" : "in the databases", value: c.found ?? c.sofar },
    { label: "Prefiltered", hint: "closest to the topic", value: c.prefiltered },
    { label: "Screened", hint: "abstracts read", value: c.screened || undefined },
    { label: "Selected", hint: "for the report", value: c.selected },
    { label: "Full text", hint: "read in full", value: c.fullText },
  ];
}

/** The progress of a research run: where it is, what it does now, how far it got, and the log behind Details. */
function RunProgress({ job }: { job: JobInfo }) {
  const running = isActive(job);
  const now = useNow(running);
  const run = readRun(job);
  const seconds = elapsedSeconds(job, now);
  const estimate = estimateFor(job.params.papers);
  const papers = typeof job.params.papers === "number" ? job.params.papers : 10;

  return (
    <>
      <header className="run-head">
        <p className="run-kicker">
          <StatusBadge job={job} />
          <span>Research run #{job.id}</span>
          {job.retry_of ? <span>retry of #{job.retry_of}</span> : null}
          <span className="hide-small">{when(job.created_at)}</span>
        </p>
        <h1 className="run-title">{capitalize(jobTitle(job))}</h1>
        <p className="run-meta">
          {job.status === "queued" ? <>Waiting <strong>{formatElapsed(seconds)}</strong></>
            : running ? <>Elapsed <strong>{formatElapsed(seconds)}</strong> · usually {estimate.time} for {papers} papers</>
            : job.status === "done" ? <>Took <strong>{formatElapsed(seconds)}</strong>{job.tokens ? ` · ${job.tokens.toLocaleString()} tokens` : ""}</>
            : <>Ran {formatElapsed(seconds)}{job.tokens ? ` · ${job.tokens.toLocaleString()} tokens` : ""}</>}
        </p>
      </header>

      <StageStepper states={run.states} facts={stageFacts(run, job.status === "done")} />

      <NowCard job={job} run={run} />

      <section className="run-section" aria-labelledby="run-funnel">
        <h2 className="run-eyebrow" id="run-funnel">From search to selection</h2>
        <ol className="run-funnel">
          {funnel(run.counts).map((t) => (
            <li key={t.label} className={t.value == null ? "is-pending" : undefined}>
              <strong>{t.value != null ? t.value.toLocaleString() : "–"}</strong>
              <span>{t.label}</span>
              <small>{t.hint}</small>
            </li>
          ))}
        </ol>
      </section>

      <details className="run-details">
        <summary>
          <ChevronRight size={15} className="chev" /> Details
          <span className="run-details-hint">{run.log.length} log entries · where the time went · AI calls</span>
        </summary>
        <div className="run-details-body">
          <RunLog log={run.log} running={running} failed={job.status === "failed" ? job.error : null} />
          <JobDetailsPanel job={job} />
        </div>
      </details>

      {running && <p className="run-leave">You can leave this page: the run keeps going and shows under Runs in the sidebar.</p>}
    </>
  );
}

/** What the run does now; when it is over: done (open the topic) or failed (which stage, why, try again). */
function NowCard({ job, run }: { job: JobInfo; run: Run }) {
  const retry = useRetryJob();
  const navigate = useNavigate();
  const c = run.counts;
  const stage = STAGES[Math.max(run.current, 0)];

  if (job.status === "done") {
    const facts = [
      c.selected != null && `${c.selected} papers selected${c.found != null ? ` from ${c.found.toLocaleString()} found` : ""}`,
      c.fullText != null && `${c.fullText} read in full text`,
    ].filter(Boolean).join(", ");
    return (
      <section className="run-now is-done" aria-live="polite">
        <p className="run-now-text"><span className="run-now-icon"><Check size={15} strokeWidth={2.5} /></span>Finished</p>
        <p className="run-now-detail">
          {facts && `${facts}. `}{run.ready ? "The papers are ready for questions." : run.note ?? ""}
        </p>
        <div className="run-actions">
          {job.topic_id && (
            <Link className="primary-button run-button" to={`/app/topics/${job.topic_id}`}>Open the topic <ArrowRight size={15} /></Link>
          )}
          <Link className="btn-outline run-button" to="/app/new">Start another research</Link>
        </div>
      </section>
    );
  }

  if (job.status === "failed") {
    return (
      <section className="run-now is-failed" role="alert">
        <p className="run-now-text"><span className="run-now-icon"><CircleAlert size={15} strokeWidth={2.5} /></span>
          Stopped while {stage.doing}</p>
        <p className="run-now-detail run-error">{job.error ? capitalize(job.error) : "The run failed without saying why."}</p>
        {retry.error && <ErrorNotice inline error={retry.error} />}
        <div className="run-actions">
          <button type="button" className="primary-button run-button" disabled={retry.isPending}
                  onClick={() => retry.mutate(job.id, { onSuccess: (next) => navigate(`/app/new?job=${next.id}`) })}>
            {retry.isPending ? <Loader2 size={15} className="spin" /> : <RotateCcw size={15} />}
            {retry.isPending ? "Starting…" : "Try again"}
          </button>
          <Link className="btn-outline run-button" to="/app/new">Start another research</Link>
        </div>
        <p className="run-now-foot">Trying again starts a new run with the same topic and number of papers.</p>
      </section>
    );
  }

  const fraction = run.now.fraction;
  return (
    <section className="run-now" aria-live="polite">
      <p className="run-eyebrow">{job.status === "queued" ? "Queued" : `Now · ${stage.label}`}</p>
      <p className="run-now-text">{run.now.text}</p>
      {run.now.detail && <p className="run-now-detail">{run.now.detail}</p>}
      {fraction != null && (
        <div className="run-bar" role="progressbar" aria-label={run.now.text} aria-valuemin={0} aria-valuemax={100}
             aria-valuenow={Math.round(fraction * 100)}>
          <span style={{ width: `${Math.max(3, fraction * 100)}%` }} />
        </div>
      )}
    </section>
  );
}

function StatusBadge({ job }: { job: JobInfo }) {
  if (job.status === "done") return <span className="run-badge is-done"><Check size={12} strokeWidth={2.75} /> Done</span>;
  if (job.status === "failed") return <span className="run-badge is-failed"><CircleAlert size={12} strokeWidth={2.5} /> Failed</span>;
  if (job.status === "queued") return <span className="run-badge"><Clock size={12} /> Queued</span>;
  return <span className="run-badge is-running"><Loader2 size={12} className="spin" /> Running</span>;
}

/** Not a research (an analysis or a prepare job opened here): its steps as a log. */
function OtherJob({ job }: { job: JobInfo }) {
  return (
    <>
      <header className="run-head">
        <p className="run-kicker"><StatusBadge job={job} /><span>Job #{job.id}</span></p>
        <h1 className="run-title">{jobTitle(job)}</h1>
      </header>
      <JobSteps job={job} title={false} />
      {job.status === "done" && job.topic_id && (
        <div className="run-actions"><Link className="primary-button run-button" to={`/app/topics/${job.topic_id}`}>
          Open the topic <ArrowRight size={15} /></Link></div>
      )}
    </>
  );
}

/** If you are watching a run when it finishes, open its topic (only on that transition, not on revisits). */
function useOpenTopicWhenDone(job: JobInfo | undefined) {
  const navigate = useNavigate();
  const wasActive = useRef(false);
  useEffect(() => {
    if (!job) return;
    if (wasActive.current && job.status === "done" && job.topic_id) navigate(`/app/topics/${job.topic_id}`);
    wasActive.current = isActive(job);
  }, [job, navigate]);
}
