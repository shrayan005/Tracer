import { Check, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { AskStage } from "../../api/types";

const STEPS = ["searching", "reading", "writing", "checking"] as const;
type Step = (typeof STEPS)[number];

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The answer's steps as the server reports them (streamed), in one quiet line: done steps say what they did,
 *  the running one says what it is doing (with its time, so a slow LLM looks slow instead of pretending). */
export function ThinkingSteps({ stage }: { stage: AskStage | null }) {
  const at = stage ? STEPS.indexOf(stage.step) : 0;     // before the first event: the search is starting
  const seconds = useSeconds(at);
  // the numbers of a step stay known after it is done (the server only sends them while it runs)
  const [seen, setSeen] = useState<{ papers?: number; passages?: number; from?: number }>({});
  if (stage?.step === "searching" && seen.papers !== stage.papers) setSeen({ ...seen, papers: stage.papers });
  if (stage?.step === "reading" && (seen.passages !== stage.passages || seen.from !== stage.papers)) {
    setSeen({ ...seen, passages: stage.passages, from: stage.papers });
  }

  const label = (step: Step, state: "done" | "now" | "next") => {
    if (step === "searching") {
      if (state === "done") return seen.papers ? `Searched ${plural(seen.papers, "paper", "papers")}` : "Searched the papers";
      return seen.papers ? `Searching ${plural(seen.papers, "paper", "papers")}` : "Searching the papers";
    }
    if (step === "reading") {
      if (state === "next") return "Read the best passages";
      if (seen.passages === 0) return "No passage matches the question";
      const what = seen.passages ? `${plural(seen.passages, "passage", "passages")} from ${plural(seen.from ?? 0, "paper", "papers")}` : "the best passages";
      return `${state === "done" ? "Read" : "Reading"} ${what}`;
    }
    if (step === "writing") return state === "done" ? "Wrote the answer" : state === "now" ? "Writing the answer" : "Write the answer";
    return state === "done" ? "Checked every quote" : state === "now" ? "Checking every quote" : "Check every quote";
  };

  return (
    <div className="ask-answer ask-working">
      <ol className="ask-steps" aria-live="polite" aria-label="Answering">
        {STEPS.map((step, i) => {
          const state = i < at ? "done" : i === at ? "now" : "next";
          return (
            <li key={step} className={`ask-step is-${state}`} aria-current={state === "now" ? "step" : undefined}>
              {state === "done" ? <Check size={13} /> : state === "now" ? <Loader2 size={13} className="spin" /> : <span className="ask-step-dot" />}
              <span>{label(step, state)}</span>
              {state === "now" && seconds >= 2 && <span className="ask-step-time">{seconds} s</span>}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** Whole seconds since `key` last changed. */
function useSeconds(key: unknown): number {
  const [count, setCount] = useState({ key, seconds: 0 });
  if (count.key !== key) setCount({ key, seconds: 0 });          // a new step: from 0 again (while rendering)
  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setCount({ key, seconds: Math.floor((Date.now() - started) / 1000) }), 500);
    return () => clearInterval(timer);
  }, [key]);
  return count.key === key ? count.seconds : 0;
}
