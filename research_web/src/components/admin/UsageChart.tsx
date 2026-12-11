import { useState } from "react";
import type { DayUsage } from "../../api/types";
import { axisLabel, axisTicks, dailyTotals, shortDay } from "../../lib/admin";
import { compactTokens } from "../../lib/format";

/** AI tokens per UTC day: one series, so one hue (the brand blue) and no legend. Thin columns from one baseline,
 *  hairline grid, today's value labelled at its cap; every column is a hover/focus target with a tooltip (tokens,
 *  calls, the providers), and the same numbers are in the table view under it. */
export function UsageChart({ rows, days, loading = false }: { rows: DayUsage[]; days: number; loading?: boolean }) {
  const data = dailyTotals(rows, days);
  const ticks = axisTicks(Math.max(...data.map((d) => d.tokens)));
  const top = ticks[ticks.length - 1];
  const [hover, setHover] = useState<number | null>(null);
  const shown = hover === null ? null : data[hover];
  const labelEvery = days > 16 ? 5 : days > 8 ? 2 : 1;
  const total = data.reduce((sum, d) => sum + d.tokens, 0);

  return (
    <figure className={loading ? "admin-chart is-loading" : "admin-chart"}>
      <div className="admin-chart-plot">
        <div className="admin-chart-grid" aria-hidden="true">
          {ticks.map((t) => (
            <div key={t} className="admin-chart-gridline" style={{ bottom: `${(t / top) * 100}%` }}>
              <span>{axisLabel(t, top)}</span>
            </div>
          ))}
        </div>
        <div className="admin-chart-cols" onMouseLeave={() => setHover(null)}>
          {data.map((d, i) => {
            const height = (d.tokens / top) * 100;
            const last = i === data.length - 1;
            return (
              <button key={d.day} type="button" className={hover === i ? "admin-chart-col active" : "admin-chart-col"}
                      aria-label={`${shortDay(d.day)}: ${d.tokens.toLocaleString("en-US")} tokens, ${d.calls} calls`}
                      onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)}>
                {d.tokens > 0 && <span className="admin-chart-bar" style={{ height: `${height}%` }} />}
                {last && d.tokens > 0 && (
                  <span className="admin-chart-cap" style={{ bottom: `${height}%` }}>{compactTokens(d.tokens)}</span>
                )}
              </button>
            );
          })}
        </div>
        {shown && hover !== null && (
          <div className="admin-chart-tip" role="status"
               style={{ left: `${((hover + 0.5) / data.length) * 100}%` }}
               data-side={hover > data.length / 2 ? "left" : "right"}>
            <strong>{shown.tokens.toLocaleString("en-US")} tokens</strong>
            <span>{shortDay(shown.day)} (UTC)</span>
            <span>{shown.calls} calls{shown.failed ? ` · ${shown.failed} failed` : ""}</span>
            {shown.providers.map((p) => (
              <span key={p.provider} className="admin-chart-tip-row">{p.provider} {compactTokens(p.tokens)}</span>
            ))}
          </div>
        )}
      </div>
      <div className="admin-chart-x" aria-hidden="true">
        {data.map((d, i) => (
          <span key={d.day}>{(data.length - 1 - i) % labelEvery === 0 ? shortDay(d.day) : ""}</span>
        ))}
      </div>
      <details className="admin-chart-table">
        <summary>Show as table · {total.toLocaleString("en-US")} tokens in {days} days</summary>
        <table className="admin-table admin-table-compact">
          <thead>
            <tr><th>Day (UTC)</th><th className="num">Tokens</th><th className="num">Calls</th>
              <th className="num">Failed</th></tr>
          </thead>
          <tbody>
            {[...data].reverse().map((d) => (
              <tr key={d.day}>
                <td>{shortDay(d.day)}</td>
                <td className="num">{d.tokens.toLocaleString("en-US")}</td>
                <td className="num">{d.calls}</td>
                <td className="num">{d.failed}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
