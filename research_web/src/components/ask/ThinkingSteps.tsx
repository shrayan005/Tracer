import { Check, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { AskStage } from "../../api/types";

const STEPS = ["searching", "reading", "writing", "checking"] as const;

/** The answer's steps as the server reports them (streamed), with its real numbers. Time shows on the step
 *  that is running, so a slow LLM looks slow instead of pretending. */
export function ThinkingSteps({ stage }: { stage: AskStage | null }) {
  const at = stage ? STEPS.indexOf(stage.step) : 0;     // before the first event: the search is starting
  const seconds = useSeconds(at);
  const label = (step: (typeof STEPS)[number]) => {
    if (step === "searching") return stage?.step === "searching" ? `Searching ${stage.papers} papers` : "Searching your papers";
    if (step === "reading") {
      if (stage?.step !== "reading") return "Reading the best passages";
      return stage.passages ? `Reading ${stage.passages} passages from ${stage.papers} ${stage.papers === 1 ? "paper" : "papers"}`
                            : "No passage matches the question";
    }
    return step === "writing" ? "Writing the answer" : "Checking every quote";
  };
  return (
    <ol className="thinking" aria-live="polite">
      {STEPS.map((step, i) => (
        <li key={step} className={i < at ? "done" : i === at ? "now" : ""}>
          {i < at ? <Check size={13} /> : i === at ? <Loader2 size={13} className="spin" /> : <span className="dot" />}
          {" "}{label(step)}
          {i === at && seconds >= 2 && <span className="thinking-time">{seconds} s</span>}
        </li>
      ))}
    </ol>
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
