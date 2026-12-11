// "What one action costs" (11 Dec 2026): typical tokens per action, and where a research run's tokens go.
// One measure, one hue: every bar is the brand blue against the same zero, and each number sits beside its bar,
// so the bars only help the eye compare. A table holds the exact figures.
import type { ActionCost, StepShare } from "../../api/types";
import { costRows, stepLabel, tokenRange } from "../../lib/admin";
import { compactTokens } from "../../lib/format";
import { Empty, Pill } from "./AdminParts";

const ESTIMATE = "Ask questions have no job id, so their calls are grouped by timing (calls less than 45 s apart "
  + "from one user are one question).";

/** A thin bar from the left edge, as long as `share` (0..1) of the row's width. Decorative: the number is beside it. */
function Bar({ share }: { share: number }) {
  return (
    <span className="admin-hbar" aria-hidden="true">
      {share > 0 && <span style={{ width: `${Math.max(share * 100, 1)}%` }} />}
    </span>
  );
}

/** Typical tokens per action: the median, the usual range (10th–90th percentile), LLM calls and how many ran.
 *  `compact`: the dashboard's version (actions that ran only; name, bar and typical tokens). */
export function ActionCostTable({ actions, compact = false }: { actions: ActionCost[]; compact?: boolean }) {
  const rows = compact ? costRows(actions).filter((a) => a.count > 0) : costRows(actions);
  if (!rows.some((a) => a.count > 0)) {
    return <Empty title="Nothing finished in this period">Numbers appear once users run research, Ask or drafts.</Empty>;
  }
  const top = Math.max(...rows.map((a) => a.median_tokens), 1);
  return (
    <div className="admin-table-wrap">
      <table className="admin-table admin-cost-table">
        <thead>
          <tr>
            <th>Action</th>
            <th className="admin-cost-typical">Typical tokens</th>
            {!compact && <>
              <th className="num hide-small">Usual range</th>
              <th className="num hide-small">LLM calls</th>
              <th className="num">Done</th>
            </>}
          </tr>
        </thead>
        <tbody>
          {rows.map((a) => a.count === 0 ? (
            <tr key={a.action} className="admin-row-quiet">
              <td>{a.label}</td>
              <td colSpan={compact ? 1 : 4} className="muted">Not run in this period</td>
            </tr>
          ) : (
            <tr key={a.action} title={`${a.label}: typically ${a.median_tokens.toLocaleString("en-US")} tokens`}>
              <td>
                <span className="admin-cost-name">
                  {a.label}
                  {a.estimated && <span title={ESTIMATE}><Pill tone="neutral">estimate</Pill></span>}
                </span>
              </td>
              <td className="admin-cost-typical">
                <div className="admin-cost-bar-cell">
                  <Bar share={a.median_tokens / top} />
                  <span className="admin-cost-figure">{compactTokens(a.median_tokens)}</span>
                </div>
              </td>
              {!compact && <>
                <td className="num hide-small muted">{tokenRange(a.low_tokens, a.high_tokens)}</td>
                <td className="num hide-small nowrap">
                  {+a.median_calls.toFixed(1)}
                  {a.failed_share >= 0.05 && (
                    <span className="admin-cost-retried" title="LLM attempts that failed and were retried or moved on">
                      {Math.round(a.failed_share * 100)}% retried
                    </span>
                  )}
                </td>
                <td className="num">{a.count.toLocaleString("en-US")}</td>
              </>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Where an average research run's tokens go, step by step (an LLM purpose each), most first. */
export function ResearchSteps({ steps, runs }: { steps: StepShare[]; runs: number }) {
  if (!runs || !steps.length) return <Empty title="No finished research runs in this period" />;
  const top = Math.max(...steps.map((s) => s.share), 0.0001);
  return (
    <ul className="admin-steps">
      {steps.map((s) => (
        <li key={s.step} title={`${stepLabel(s.step)}: ${s.tokens.toLocaleString("en-US")} tokens and ${s.calls} `
                               + `LLM calls per run`}>
          <span className="admin-steps-name">{stepLabel(s.step)}</span>
          <Bar share={s.share / top} />
          <span className="admin-steps-figure">
            <b>{compactTokens(s.tokens)}</b>
            <span className="muted">{Math.round(s.share * 100)}%</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
