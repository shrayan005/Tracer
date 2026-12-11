import { useSearchParams } from "react-router-dom";
import { useAdminCosts, useAdminOverview, useAdminSpend, useAdminUsage } from "../../api/queries";
import { ActionCostTable, ResearchSteps } from "../../components/admin/ActionCosts";
import { AdminHeader, Card, LoadingRows, Meter } from "../../components/admin/AdminParts";
import { ProvidersTable, SpendTable } from "../../components/admin/AdminTables";
import { UsageChart } from "../../components/admin/UsageChart";
import { ErrorNotice } from "../../components/ErrorNotice";
import { budgetView, researchLead } from "../../lib/admin";

const RANGES: [number, string][] = [[1, "Today"], [7, "7 days"], [14, "14 days"], [30, "30 days"]];
const COST_RANGES: [number, string][] = [[7, "7 days"], [30, "30 days"], [90, "90 days"]];   // medians need runs

/** The AI side of the app: providers (unblock), today's budgets, and token use over a chosen range. */
export function AiPage() {
  const overview = useAdminOverview();
  const [params, setParams] = useSearchParams();
  const days = RANGES.find(([d]) => String(d) === params.get("days"))?.[0] ?? 7;
  const spend = useAdminSpend(days);
  const usage = useAdminUsage(Math.max(days, 7));          // a one-day chart says nothing: at least a week
  const costDays = COST_RANGES.find(([d]) => String(d) === params.get("costs"))?.[0] ?? 30;
  const costs = useAdminCosts(costDays);
  const lead = costs.data ? researchLead(costs.data) : null;
  const o = overview.data;
  const setParam = (key: string, value: number, fallback: number) => {
    const next = new URLSearchParams(params);
    if (value === fallback) next.delete(key);
    else next.set(key, String(value));
    setParams(next, { replace: true });
  };

  return (
    <>
      <AdminHeader title="AI & usage" sub="Providers, today's budgets, and where the tokens go." />
      {overview.error && <ErrorNotice error={overview.error} failed="Couldn't load the providers" />}

      <div className="admin-grid-2 admin-grid-wide-left">
        <Card title="Providers">
          {o ? <ProvidersTable providers={o.providers} /> : <LoadingRows rows={3} />}
          <p className="admin-card-foot">Blocked = the circuit breaker saw a limit (per minute, per day) or a rejected key or
            model, and sends work to the other providers until it ends.</p>
        </Card>
        <Card title="Budgets today">
          {o ? (
            <ul className="admin-meters">
              {o.budgets.map((b) => {
                const v = budgetView(b);
                return (
                  <li key={b.name}>
                    <div className="admin-meter-head"><span>{b.name}</span><span className="admin-meter-figure">{v.text}</span></div>
                    {v.share !== null && <Meter share={v.share} level={v.level} label={b.name} />}
                  </li>
                );
              })}
            </ul>
          ) : <LoadingRows rows={3} />}
          <p className="admin-card-foot">Set in the server's <code>.env</code>: GLOBAL_DAILY_TOKEN_BUDGET, DAILY_TOKEN_BUDGET,
            LLM_DAILY_USD_BUDGETS.</p>
        </Card>
      </div>

      <div className="admin-section-head">
        <h2>What one action costs</h2>
        <div className="admin-segmented" role="group" aria-label="Period for the action costs">
          {COST_RANGES.map(([d, label]) => (
            <button key={d} type="button" aria-pressed={costDays === d} className={costDays === d ? "active" : undefined}
                    onClick={() => setParam("costs", d, 30)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {costs.error ? <ErrorNotice error={costs.error} failed="Couldn't load the action costs" /> : (
        <div className="admin-grid-2 admin-grid-wide-left">
          <Card title="Typical tokens per action" className={costs.isPlaceholderData ? "is-loading" : undefined}>
            {costs.data ? <ActionCostTable actions={costs.data.actions} /> : <LoadingRows rows={6} />}
            <p className="admin-card-foot">Typical = the middle value of the actions that finished; most fall inside the
              usual range (10th–90th percentile). Tokens = input + output + thinking. LLM calls count retries too.</p>
          </Card>
          <Card title="Where a research run's tokens go" className={costs.isPlaceholderData ? "is-loading" : undefined}>
            {costs.data ? (
              <>
                {lead && (
                  <p className="admin-cost-lead">A research run typically uses <b>{lead.typical} tokens</b> (usually{" "}
                    {lead.range}); the biggest step is to {lead.step}: <b>{lead.share}%</b>.</p>
                )}
                <ResearchSteps steps={costs.data.research_steps} runs={costs.data.research_runs} />
                {costs.data.research_runs > 0 && (
                  <p className="admin-card-foot">Average per run over {costs.data.research_runs} finished
                    run{costs.data.research_runs === 1 ? "" : "s"}. Readings reused from an earlier topic cost
                    nothing, so runs on familiar papers are cheaper.</p>
                )}
              </>
            ) : <LoadingRows rows={5} />}
          </Card>
        </div>
      )}

      <div className="admin-section-head">
        <h2>Usage</h2>
        <div className="admin-segmented" role="group" aria-label="Period">
          {RANGES.map(([d, label]) => (
            <button key={d} type="button" aria-pressed={days === d} className={days === d ? "active" : undefined}
                    onClick={() => setParam("days", d, 7)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      <Card title="AI tokens per day (UTC)" action={<span className="muted small">Last {Math.max(days, 7)} days</span>}>
        {usage.error ? <ErrorNotice error={usage.error} failed="Couldn't load the usage" />
          : usage.data ? <UsageChart rows={usage.data} days={Math.max(days, 7)} loading={usage.isPlaceholderData} />
          : <LoadingRows rows={5} />}
      </Card>
      <Card title={`Tokens by purpose · ${days === 1 ? "today" : `last ${days} days`}`}
            className={spend.isPlaceholderData ? "is-loading" : undefined}>
        {spend.error ? <ErrorNotice error={spend.error} failed="Couldn't load the usage" />
          : spend.data ? <SpendTable spend={spend.data} /> : <LoadingRows rows={5} />}
      </Card>
    </>
  );
}
