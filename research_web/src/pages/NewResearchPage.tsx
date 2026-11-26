import { ArrowRight, BookOpen, ChevronDown, Filter, Loader2, Plus, RotateCcw, Route, Search, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useOutletContext, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { isActive, useJob, useJobs, useRetryJob, useStartResearch, useUsage, type PaperCount } from "../api/queries";
import type { JobInfo } from "../api/types";
import { Composer } from "../components/Composer";
import { JobSteps } from "../components/JobSteps";
import { Menu } from "../components/Menu";
import { OptionCard } from "../components/OptionCard";
import { jobTitle } from "../lib/format";
import type { LayoutContext } from "../layout/AppLayout";
import { PageHeader } from "../layout/PageHeader";

const MIN = 3, MAX = 300;

/** Start a research, and follow a run (?job=ID): its steps live in the right panel. */
export function NewResearchPage() {
  const [search] = useSearchParams();
  const jobId = search.get("job") ? Number(search.get("job")) : null;
  const job = useJob(jobId);
  const { setPanel } = useOutletContext<LayoutContext>();

  useEffect(() => { setPanel(job.data ? <JobSteps job={job.data} /> : null); }, [job.data, setPanel]);
  useEffect(() => () => setPanel(null), [setPanel]);
  useOpenTopicWhenDone(job.data);

  if (!jobId) return <StartForm />;
  return (
    <>
      <PageHeader title={job.data ? jobTitle(job.data) : "Research"}
                  actions={<Link to="/app/new" className="icon-button" title="New research" aria-label="New research"><Plus size={18} /></Link>} />
      <div className="main-body">
        <div className="column">
          {job.isPending && <Loader2 size={16} className="spin muted" />}
          {job.data && <RunStatus job={job.data} />}
          {job.error && <p className="error">{job.error.message}</p>}
        </div>
      </div>
    </>
  );
}

const EXAMPLES = [
  { title: "Creatine supplementation in older adults", hint: "strength, muscle and safety, with citations you can check" },
  { title: "Caffeine and endurance performance", hint: "what the trials agree and disagree on" },
  { title: "Sleep deprivation and memory", hint: "one clear summary, linked to the sources" },
  { title: "Intermittent fasting and weight loss", hint: "the evidence, ranked by study quality" },
];

const how = (n: number) => [
  { icon: Route, title: "Plan", text: "turns your topic into search queries" },
  { icon: Search, title: "Search", text: "academic databases; an agent fills the gaps" },
  { icon: Filter, title: "Screen", text: `AI reads abstracts, keeps the best ${n}` },
  { icon: BookOpen, title: "Read", text: "free full texts where they exist" },
  { icon: Sparkles, title: "Report", text: "summaries, connections, evidence gaps" },
];

/** The choices, with rough time and token use (measured: 10 papers ~2-5 min, ~40-80k tokens). */
const COUNTS: { n: PaperCount; time: string; tokens: string }[] = [
  { n: 5, time: "1–3 min", tokens: "25–45k" },
  { n: 10, time: "2–5 min", tokens: "40–80k" },
  { n: 15, time: "3–8 min", tokens: "60–115k" },
  { n: 20, time: "4–10 min", tokens: "80–150k" },
];

/** The home of the app, like a new chat: a short intro, starting points, and the input box at the bottom. */
function StartForm() {
  const [topic, setTopic] = useState("");
  const [papers, setPapers] = useState<PaperCount>(10);
  const [showStarts, setShowStarts] = useState(true);
  const chosen = COUNTS.find((c) => c.n === papers)!;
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
  const pick = useCallback((i: number) => {                  // a starting point fills the box; you can still edit it
    setTopic(EXAMPLES[i].title.toLowerCase());
    setShowStarts(false);
    box.current?.focus();
  }, []);
  const left = usage.data?.remaining ?? null;
  const low = left !== null && usage.data !== undefined && left < usage.data.daily_budget * 0.1;

  return (
    <>
      <PageHeader title="New research" />
      <div className="chat">
        <div className="chat-scroll">
          <div className="column intro">
            <h2 className="intro-title">Hey, I’m Tracer</h2>
            <p>I answer questions you would normally have to dig through papers to resolve. I find the studies, read
              them, bring the evidence together, and trace every claim back to the passage it came from.</p>
            <p>Choose a starting point below, or type your own topic.</p>

            <ol className="how-inline">
              {how(papers).map(({ icon: Icon, title, text: what }) => (
                <li key={title}><Icon size={14} /> <strong>{title}</strong> <span className="muted">{what}</span></li>
              ))}
            </ol>
            <p className="muted small">About {chosen.time} for {papers} papers. You can leave this page: the run keeps
              going, then prepares the papers so you can ask them questions.</p>

            {running && (
              <div className="notice">
                <Loader2 size={15} className="spin" />
                <span>A research is running: <strong>{jobTitle(running)}</strong>. One at a time.</span>
                <Link className="notice-link" to={`/app/new?job=${running.id}`}>Follow it <ArrowRight size={13} /></Link>
              </div>
            )}
          </div>
        </div>

        <div className="dock">
          {showStarts && !topic && (
            <OptionCard title="How do you want to start?" options={EXAMPLES} onPick={pick} onSkip={() => setShowStarts(false)} />
          )}
          <Composer value={topic} onChange={setTopic} onSubmit={submit} canSubmit={canStart} busy={start.isPending}
                    submitLabel="Start research" maxLength={MAX} autoFocus inputRef={box} ariaLabel="Research topic"
                    placeholder="What do you want to research?"
                    tools={
                      <Menu up align="right" className="composer-tool" title="Papers to read" items={[
                        { heading: "Papers to read" },
                        ...COUNTS.map((c) => ({
                          label: `${c.n} papers`, hint: `~${c.time} · ${c.tokens} tokens`, active: c.n === papers,
                          onSelect: () => setPapers(c.n),
                        })),
                      ]}>
                        {papers} papers <ChevronDown size={14} />
                      </Menu>
                    } />
          {start.error && <StartError error={start.error} runningId={running?.id} />}
          <p className={low ? "composer-hint warn" : "composer-hint"}>
            Enter to start · Shift+Enter for a new line
            {topic.length > MAX - 30 && ` · ${topic.length}/${MAX}`}
            {usage.data && left !== null
              && ` · ${left.toLocaleString()} of ${usage.data.daily_budget.toLocaleString()} tokens left today (this uses about ${chosen.tokens})`}
          </p>
        </div>
      </div>
    </>
  );
}

function StartError({ error, runningId }: { error: Error; runningId?: number }) {
  if (error instanceof ApiError && error.status === 429) {
    return <p className="error dock-error">{error.message}</p>;              // "budget used up: resets at 00:00 UTC"
  }
  if (error instanceof ApiError && error.status === 409 && runningId) {
    return <p className="error dock-error">{error.message} · <Link className="link-button" to={`/app/new?job=${runningId}`}>follow it</Link></p>;
  }
  return <p className="error dock-error">{error.message}</p>;
}

function RunStatus({ job }: { job: JobInfo }) {
  const retry = useRetryJob();
  const navigate = useNavigate();
  return (
    <div className="intro">
      {isActive(job) && (
        <p>Running in the background: the steps appear on the right as they happen. You can leave this page;
          the run keeps going and shows in the sidebar.</p>
      )}
      {job.status === "done" && job.topic_id && (
        <p><Link className="small-button inline-flex" to={`/app/topics/${job.topic_id}`}>Open the topic <ArrowRight size={14} /></Link></p>
      )}
      {job.status === "failed" && (
        <>
          <p className="error">This run failed: {job.error}</p>
          {retry.error && <p className="error">{retry.error.message}</p>}
          <button className="small-button inline-flex" disabled={retry.isPending}
                  onClick={() => retry.mutate(job.id, { onSuccess: (next) => navigate(`/app/new?job=${next.id}`) })}>
            <RotateCcw size={14} /> {retry.isPending ? "Starting…" : "Try again"}
          </button>
        </>
      )}
      <p className="muted" style={{ marginTop: 24 }}><Link className="link-button" to="/app/new">Start another research</Link></p>
    </div>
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
