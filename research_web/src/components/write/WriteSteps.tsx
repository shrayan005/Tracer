import { Check } from "lucide-react";
import { WRITE_STEPS } from "../../lib/draft";

/** Where you are in making a draft: Choose → Plan → Edit outline → Write → Read & export. `failed` marks the
 *  current step as the one that went wrong. */
export function WriteSteps({ current, failed = false }: { current: number; failed?: boolean }) {
  return (
    <ol className="write-steps" aria-label="Steps">
      {WRITE_STEPS.map((label, i) => {
        const state = i < current ? "done" : i === current ? (failed ? "failed" : "current") : "todo";
        return (
          <li key={label} className={`write-step ${state}`} aria-current={i === current ? "step" : undefined}>
            <span className="write-step-dot" aria-hidden>{state === "done" ? <Check size={12} /> : i + 1}</span>
            <span className="write-step-label">{label}</span>
          </li>
        );
      })}
    </ol>
  );
}
