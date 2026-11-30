import { Loader2 } from "lucide-react";
import type { AgentStepInfo } from "../../api/types";

const AGENT_ICONS: Record<AgentStepInfo["action"], string> = {
  search: "🔍", read_section: "📖", list_papers: "📋", answer: "✍️", check: "✓",
};

/** What the research agent did, step by step: open while it works, folded under a finished answer. */
export function AgentTrace({ steps, working }: { steps: AgentStepInfo[]; working?: boolean }) {
  const list = (
    <ol className="agent-steps">
      {steps.map((s) => (
        <li key={s.n} className={s.action === "check" ? (s.result.includes("✓") ? "agent-step ok" : "agent-step warn")
                                                     : "agent-step"}>
          <span className="agent-icon" aria-hidden>{AGENT_ICONS[s.action]}</span>
          <span className="agent-body">
            <span className="agent-thought">{s.thought}</span>
            <span className="agent-meta">
              {s.input && <code>{s.input}</code>}
              <span>{s.result}</span>
            </span>
          </span>
        </li>
      ))}
      {working && (
        <li className="agent-step now">
          <Loader2 size={13} className="spin" />
          <span className="agent-thought">{steps.length ? "Deciding the next step…" : "Reading the question and the papers…"}</span>
        </li>
      )}
    </ol>
  );
  if (working) return <div className="agent-trace" aria-live="polite">{list}</div>;
  const searches = steps.filter((s) => s.action === "search" || s.action === "read_section").length;
  const answers = steps.filter((s) => s.action === "answer").length;
  return (
    <details className="agent-trace">
      <summary>How the agent worked · {searches} search{searches === 1 ? "" : "es"} and reads
        {answers > 1 ? ` · answered ${answers}× (the first failed a check)` : ""}</summary>
      {list}
    </details>
  );
}
