// A research run's progress, read from its live messages (job.progress): which of the five stages it is in, one
// plain sentence for what it does now (with a live number where a message has one), the funnel of counts, and the
// log in plain words. The messages are written by the backend (research_service.py, discovery_service.py,
// index_service.py, synthesis_service.py); a message this file doesn't know keeps the stage it came in.
// Pure: unit-tested (progress.test.ts).

export type StageKey = "plan" | "search" | "screen" | "read" | "report";
export type StageState = "done" | "current" | "todo" | "failed";

export const STAGES: { key: StageKey; label: string; what: string; doing: string }[] = [
  { key: "plan", label: "Plan", what: "Turns the topic into search queries", doing: "planning" },
  { key: "search", label: "Search", what: "Academic databases, then the papers they cite", doing: "searching" },
  { key: "screen", label: "Screen", what: "Reads abstracts and keeps the relevant ones", doing: "screening" },
  { key: "read", label: "Read", what: "Free full texts where they exist", doing: "reading the papers" },
  { key: "report", label: "Report", what: "Summaries, connections and evidence gaps", doing: "writing the report" },
];

/** How many papers a run picks, with its rough time and token use (measured: 10 papers ~2-5 min, ~40-80k). */
export type PaperCount = 5 | 10 | 15 | 20;
export const COUNTS: { n: PaperCount; time: string; tokens: string }[] = [
  { n: 5, time: "1–3 min", tokens: "25–45k" },
  { n: 10, time: "2–5 min", tokens: "40–80k" },
  { n: 15, time: "3–8 min", tokens: "60–115k" },
  { n: 20, time: "4–10 min", tokens: "80–150k" },
];
/** The estimate for a run's paper count (runs from before the choice existed picked 10, the default). */
export const estimateFor = (papers: unknown) => COUNTS.find((c) => c.n === papers) ?? COUNTS[1];

// ---------- which stage a message belongs to ----------

const STAGE_OF: [RegExp, StageKey][] = [
  [/^planning and searching/, "plan"],
  [/^round \d+:|^search agent|^citations:|^found \d+ unique papers/, "search"],
  [/^comparing up to|^embedding unavailable|had no abstract|^screening papers|relevant papers already|^only \d+ of \d+ papers in the last round/, "screen"],
  [/^looking for free full texts|^full text for|for questions at the same time|^reading \d+ selected papers|already read for an earlier topic/, "read"],
  [/^analysing|^connecting the papers|^finding gaps|same papers and claims|^saved$|^preparing \d+ papers for questions|^embedded \d+ of|ready for questions|preparing for questions continues/, "report"],
];

/** The stage a message belongs to, or null when it can't be told (a warning, say). */
export function stageOf(message: string): StageKey | null {
  const m = message.trim().toLowerCase();
  return STAGE_OF.find(([re]) => re.test(m))?.[1] ?? null;
}

// ---------- the log in plain words ----------

export type LogLine = { text: string; detail?: string };

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const quoted = (s: string) => [...s.matchAll(/"([^"]+)"/g)].map((m) => m[1]);

/** One message as a log line: same facts, plainer words; long lists (queries, wordings) go to `detail`. */
export function humanize(message: string): LogLine {
  const m = message.trim();
  let x: RegExpMatchArray | null;
  if ((x = m.match(/^round (\d+): searching (.+)$/))) {
    const queries = quoted(x[2]);
    return { text: `Round ${x[1]}: searching ${queries.length} more ${queries.length === 1 ? "query" : "queries"}`,
             detail: queries.join(" · ") };
  }
  if (/^search agent: done, the results cover the topic/.test(m)) return { text: "Search check: the results cover the topic" };
  // the wordings it found are the next round's queries: listed once, on that round's line
  if (/^search agent: titles use wording no query searched yet/.test(m)) return { text: "Search check: titles use wording no query has searched yet" };
  if ((x = m.match(/^search agent unavailable: (.+)$/))) return { text: `Search check unavailable: ${x[1]}` };
  if ((x = m.match(/^search agent: (.+)$/))) return { text: "Search check", detail: x[1] };
  if ((x = m.match(/^citations: (\d+) best papers' references and citing papers, \+(\d+) new papers/))) {
    return { text: `Followed the citations of the ${x[1]} best papers: +${x[2]} new papers` };
  }
  if ((x = m.match(/^found (\d+) unique papers in ([\d.]+)s/))) return { text: `Found ${x[1]} unique papers in ${x[2]} s` };
  if ((x = m.match(/^comparing up to (\d+) papers with the brief/))) {
    return { text: `Ranking up to ${x[1]} papers by how closely they match the topic` };
  }
  if ((x = m.match(/^screening papers (\d+)-(\d+) of (\d+)/))) return { text: `Screening abstracts ${x[1]}–${x[2]} of ${x[3]}` };
  if (m === "saved") return { text: "Results saved" };
  if ((x = m.match(/^embedded (\d+) of (\d+) passages/))) return { text: `Prepared ${x[1]} of ${x[2]} passages for questions` };
  return { text: cap(m.replace(/\s*with the LLM/i, "").replace(/\.\.\.$|…$/, "")) };
}

// ---------- the whole run ----------

export type Counts = {
  planned?: number;        // the plan's own search queries
  queries?: number;        // search queries run (the plan's + the search check's)
  sofar?: number;          // papers found so far while searching
  found?: number;          // unique papers found, once searching is over
  prefiltered?: number;    // the closest papers, kept for screening
  screened?: number;       // abstracts screened
  relevant?: number;       // relevant papers, when a message says it
  selected?: number;
  fullText?: number;
  passages?: number;       // passages prepared for questions (of passagesTotal)
  passagesTotal?: number;
};

export type Now = { stage: StageKey | null; text: string; detail?: string; fraction?: number };

export type Entry = LogLine & { at: string; offsetS: number; stage: StageKey | null };

export type Run = {
  current: number;         // index in STAGES of the stage reached (-1: none yet)
  states: StageState[];    // one per stage
  now: Now;                // what it does now (while running) or did last
  counts: Counts;
  log: Entry[];
  ready: boolean;          // "ready for questions" was said
  note?: string;           // a last word worth showing when done (preparing continues later, say)
};

type JobLike = {
  status: "queued" | "running" | "done" | "failed";
  progress?: { at: string; message: string }[];
  started_at?: string | null;
  created_at: string;
};

const num = (s: string) => Number(s);

/** Read a research run from its messages. */
export function readRun(job: JobLike): Run {
  const steps = job.progress ?? [];
  const start = Date.parse(job.started_at ?? job.created_at);
  const counts: Counts = {};
  let current = -1;
  let stage: StageKey | null = null;
  let ready = false;
  let note: string | undefined;
  const log: Entry[] = [];

  steps.forEach((s, i) => {
    const m = s.message.trim();
    const own = stageOf(m);
    if (own) {
      const at = STAGES.findIndex((st) => st.key === own);
      if (at > current) current = at;             // stages only move forward
      stage = STAGES[current].key;
    }
    log.push({ ...humanize(m), at: s.at, offsetS: Math.max(0, Math.round((Date.parse(s.at) - start) / 1000)),
               stage: own ?? stage });
    let x: RegExpMatchArray | null;
    if ((x = m.match(/^round 1: (\d+) papers from (\d+) queries/))) {
      counts.sofar = num(x[1]); counts.planned = counts.queries = num(x[2]);
    } else if ((x = m.match(/^round \d+: searching (.+)$/))) {
      counts.queries = (counts.queries ?? 0) + quoted(x[1]).length;
    } else if ((x = m.match(/^round \d+: \+(\d+) new papers/)) || (x = m.match(/^citations: .*\+(\d+) new papers/))) {
      counts.sofar = (counts.sofar ?? 0) + num(x[1]);
    } else if ((x = m.match(/^found (\d+) unique papers/))) {
      counts.found = counts.sofar = num(x[1]);
    } else if ((x = m.match(/^screening papers (\d+)-(\d+) of (\d+)/))) {
      counts.prefiltered = num(x[3]);
      // this batch is being screened now: it counts once a later message shows it is over
      counts.screened = i < steps.length - 1 || job.status !== "running" ? num(x[2]) : num(x[1]) - 1;
    } else if ((x = m.match(/^(\d+) relevant papers already/))) {
      counts.relevant = num(x[1]);
    } else if ((x = m.match(/^full text for (\d+) of (\d+) selected papers/))) {
      counts.fullText = num(x[1]); counts.selected = num(x[2]);
    } else if ((x = m.match(/^reading (\d+) selected papers/))) {
      counts.selected = num(x[1]);
    } else if ((x = m.match(/^preparing \d+ papers for questions \((\d+) passages\)/))) {
      counts.passagesTotal = num(x[1]); counts.passages = 0;
    } else if ((x = m.match(/^embedded (\d+) of (\d+) passages/))) {
      counts.passages = num(x[1]); counts.passagesTotal = num(x[2]);
    }
    if (/^ready for questions/.test(m)) ready = true;
    if (/^not ready for questions|preparing for questions continues/.test(m)) note = cap(m);
  });

  if (job.status === "queued") current = -1;
  const states: StageState[] = STAGES.map((_, i) => {
    if (job.status === "done") return "done";
    if (i < current) return "done";
    if (i === current || (current === -1 && i === 0 && job.status !== "queued")) {
      return job.status === "failed" ? "failed" : "current";
    }
    return "todo";
  });
  if (job.status === "running" && current === -1) current = 0;   // started, nothing said yet: planning
  if (job.status === "failed" && current === -1) current = 0;

  const last = steps.length ? steps[steps.length - 1].message.trim() : "";
  return { current, states, now: nowFrom(last, counts, job.status), counts, log, ready, note };
}

/** One sentence for the last message, with its live number where it has one. */
export function nowFrom(message: string, c: Counts, status: JobLike["status"] = "running"): Now {
  const stage = stageOf(message);
  const m = message.toLowerCase();
  const sofar = c.sofar != null ? `${c.sofar.toLocaleString()} papers so far` : undefined;
  let x: RegExpMatchArray | null;
  if (status === "queued") return { stage: null, text: "Waiting for a free worker to start the run" };
  if (!message) return { stage: "plan", text: "Starting the run" };
  if (stage === "plan") return { stage, text: "Turning the topic into search queries and running the first searches" };
  if ((x = m.match(/^round 1: (\d+) papers from (\d+) queries/))) {
    return { stage, text: `First searches found ${x[1]} papers`, detail: "Checking the titles for wording no query has searched yet" };
  }
  if (/^search agent: done/.test(m)) return { stage, text: "The searches cover the topic", detail: sofar };
  if (/^search agent/.test(m)) return { stage, text: "Checking the results for wording no query has searched yet", detail: sofar };
  if ((x = m.match(/^round (\d+): searching (.+)$/))) {
    const n = quoted(x[2]).length;
    return { stage, text: `Search round ${x[1]}: ${n} more ${n === 1 ? "query" : "queries"}`, detail: sofar };
  }
  if ((x = m.match(/^round (\d+): \+(\d+) new papers/))) return { stage, text: `Search round ${x[1]} added ${x[2]} papers`, detail: sofar };
  if ((x = m.match(/^citations: (\d+) best papers.*\+(\d+) new papers/))) {
    return { stage, text: `Followed the citations of the ${x[1]} best papers: +${x[2]} papers`, detail: sofar };
  }
  if ((x = m.match(/^found (\d+) unique papers/))) return { stage, text: `Found ${x[1]} unique papers`, detail: "Ranking them by how closely they match the topic" };
  if ((x = m.match(/^comparing up to (\d+) papers/))) return { stage, text: `Ranking up to ${x[1]} papers by how closely they match the topic` };
  if ((x = m.match(/^(\d+) of (\d+) papers had no abstract: (\d+) filled in/))) {
    return { stage, text: `Filled in ${x[3]} of ${x[1]} missing abstracts`, detail: "Screening starts next" };
  }
  if ((x = m.match(/^screening papers (\d+)-(\d+) of (\d+)/))) {
    const [from, to, of] = [num(x[1]), num(x[2]), num(x[3])];
    return { stage, text: `Screening abstracts ${from}–${to} of ${of}`, detail: "The closest papers to the topic, best first",
             fraction: (from - 1) / of };
  }
  if ((x = m.match(/^(\d+) relevant papers already/))) return { stage, text: `${x[1]} relevant papers found: screening stopped early` };
  if (/^only \d+ of \d+ papers in the last round were relevant/.test(m)) return { stage, text: "Few relevant papers left: screening stopped early" };
  if ((x = m.match(/^looking for free full texts of (?:the best )?(\d+)( more)?/))) {
    return { stage, text: `Looking for free full texts of the ${x[2] ? `next ${x[1]}` : `${x[1]} best`} papers` };
  }
  if ((x = m.match(/^full text for (\d+) of (\d+) selected papers/))) return { stage, text: `Full text found for ${x[1]} of ${x[2]} selected papers` };
  if ((x = m.match(/^(?:preparing the |reading )(\d+) (?:selected )?papers/))) {
    return { stage, text: `Reading the ${x[1]} selected papers`, detail: "Summary, claims and study quality of each" };
  }
  if ((x = m.match(/^analysing (\d+) papers/))) return { stage, text: `Analysing the ${x[1]} papers` };
  if (/^connecting the papers/.test(m)) return { stage, text: "Connecting the papers: where they agree and disagree" };
  if (/^finding gaps/.test(m)) return { stage, text: "Finding gaps in the evidence" };
  if (m === "saved") return { stage, text: "Results saved", detail: "Preparing the papers for questions" };
  if (/^preparing \d+ papers for questions|^embedded/.test(m) && c.passagesTotal) {
    return { stage, text: "Preparing the papers for questions",
             detail: `${(c.passages ?? 0).toLocaleString()} of ${c.passagesTotal.toLocaleString()} passages`,
             fraction: (c.passages ?? 0) / c.passagesTotal };
  }
  if (/^ready for questions/.test(m)) return { stage, text: "Ready for questions" };
  return { stage, text: humanize(message).text };
}

/** 95 -> "1m 35s", 42 -> "42s" */
export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

/** 5 -> "0:05", 95 -> "1:35": a log line's time since the run started */
export const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
