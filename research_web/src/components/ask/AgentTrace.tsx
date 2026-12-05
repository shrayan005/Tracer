import { AlertTriangle, BookOpen, Check, ListOrdered, Loader2, PenLine, Search, type LucideIcon } from "lucide-react";
import type { AgentStepInfo } from "../../api/types";

/** Each kind of step, in plain words (what was done, not who did it). */
const ACTIONS: Record<AgentStepInfo["action"], { icon: LucideIcon; label: string }> = {
  search: { icon: Search, label: "Searched" },
  read_section: { icon: BookOpen, label: "Read a section" },
  list_papers: { icon: ListOrdered, label: "Listed the papers" },
  answer: { icon: PenLine, label: "Wrote an answer" },
  check: { icon: Check, label: "Checked the quotes" },
};

/** What Agent mode did, step by step: open while it works, folded under a finished answer. */
export function AgentTrace({ steps, working }: { steps: AgentStepInfo[]; working?: boolean }) {
  const list = (
    <ol className="ask-trace-list">
      {steps.map((s) => {
        const failed = s.action === "check" && !s.result.includes("✓");
        const { icon, label } = ACTIONS[s.action] ?? { icon: Check, label: s.action };
        const Icon = failed ? AlertTriangle : icon;
        return (
          <li key={s.n} className={`ask-trace-step${s.action === "check" ? (failed ? " is-warn" : " is-ok") : ""}`}>
            <Icon size={13} className="ask-trace-icon" aria-hidden />
            <span className="ask-trace-body">
              <span className="ask-trace-head">
                <span className="ask-trace-label">{label}</span>
                {s.input && <code>{s.input}</code>}
                <span className="ask-trace-result">{s.result}</span>
              </span>
              {s.thought && <span className="ask-trace-thought">{s.thought}</span>}
            </span>
          </li>
        );
      })}
      {working && (
        <li className="ask-trace-step is-now">
          <Loader2 size={13} className="spin ask-trace-icon" aria-hidden />
          <span className="ask-trace-body">
            <span className="ask-trace-label">{steps.length ? "Choosing the next step…" : "Reading the question and the list of papers…"}</span>
          </span>
        </li>
      )}
    </ol>
  );
  if (working) {
    return (
      <div className="ask-answer ask-working">
        <div className="ask-trace" aria-live="polite">
          <p className="ask-eyebrow">Agent steps · {steps.length}</p>
          {list}
        </div>
      </div>
    );
  }
  const reads = steps.filter((s) => s.action === "search" || s.action === "read_section").length;
  const answers = steps.filter((s) => s.action === "answer").length;
  return (
    <details className="ask-trace">
      <summary>
        How this answer was found · {reads} {reads === 1 ? "search or read" : "searches and reads"}
        {answers > 1 ? ` · answered ${answers} times (an earlier answer failed a check)` : ""}
      </summary>
      {list}
    </details>
  );
}
