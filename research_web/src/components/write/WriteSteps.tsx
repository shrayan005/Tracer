import { Check } from "lucide-react";
import { WRITE_STEPS } from "../../lib/draft";

/** Where you are in making a draft: Choose → Plan → Edit outline → Write → Read & export. `failed` marks the
 *  current step as the one that went wrong. `compact`: one short line ("Step 5 of 5 · Read & export" with five
 *  small bars), for the finished draft's toolbar, where the full stepper would only take room. */
export function WriteSteps({ current, failed = false, compact = false }: { current: number; failed?: boolean; compact?: boolean }) {
  if (compact) {
    return (
      <p className="write-steps-compact">
        <span className="write-steps-bars" aria-hidden>
          {WRITE_STEPS.map((label, i) => <span key={label} className={i <= current ? "on" : undefined} />)}
        </span>
        <span>Step {current + 1} of {WRITE_STEPS.length}<span className="write-steps-sep" aria-hidden> · </span>
          <strong>{WRITE_STEPS[current]}</strong></span>
      </p>
    );
  }
  return (
    <ol className="write-steps" aria-label="Steps">
      {WRITE_STEPS.map((label, i) => {
        const state = i < current ? "done" : i === current ? (failed ? "failed" : "current") : "todo";
        return (
          <li key={label} className={`write-step ${state}`} aria-current={i === current ? "step" : undefined}>
            <span className="write-step-dot" aria-hidden>{state === "done" ? <Check size={12} strokeWidth={2.5} /> : i + 1}</span>
            <span className="write-step-label">{label}</span>
          </li>
        );
      })}
    </ol>
  );
}
