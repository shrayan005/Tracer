import { AlertTriangle, ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";
import { useAdminActions, useAdminCosts, useAdminJobs, useAdminOverview, useAdminUsage } from "../../api/queries";
import { ActionCostTable } from "../../components/admin/ActionCosts";
import { AdminHeader, Card, Empty, LoadingRows, Meter, ProviderState, StatTile } from "../../components/admin/AdminParts";
import { ActivityList, fullDate } from "../../components/admin/AdminTables";
import { UsageChart } from "../../components/admin/UsageChart";
import { ErrorNotice } from "../../components/ErrorNotice";
import { budgetView } from "../../lib/admin";
import { compactTokens, jobTitle, relativeDate } from "../../lib/format";

const CHART_DAYS = 14;

/** The admin's first page: today's numbers, AI use over two weeks, what is blocked or failing, and recent changes. */
export function DashboardPage() {
  const overview = useAdminOverview();
  const usage = useAdminUsage(CHART_DAYS);
  const failed = useAdminJobs("failed");
  const actions = useAdminActions(6);
  const costs = useAdminCosts(30);
  const o = overview.data;
  const tokensToday = o?.spend.reduce((sum, r) => sum + r.tokens, 0);
  const blocked = o?.providers.filter((p) => p.state === "blocked") ?? [];
  const resets = o ? new Date(o.resets_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";

  return (
    <>
      <AdminHeader title="Dashboard" sub={o ? `Today so far (UTC) · budgets reset at ${resets} your time` : "Today so far (UTC)"} />
      {overview.error && <ErrorNotice error={overview.error} failed="Couldn't load the dashboard" />}

      {blocked.length > 0 && (
        <div className="admin-banner warn" role="status">
          <AlertTriangle size={16} aria-hidden="true" />
          <span><b>{blocked.map((p) => p.provider).join(", ")}</b> {blocked.length === 1 ? "is" : "are"} blocked by the
            circuit breaker. New AI work goes to the other providers.</span>
          <Link to="/admin/ai" className="admin-banner-link">Review <ArrowRight size={14} /></Link>
        </div>
      )}

      <div className="admin-stats">
        <StatTile label="Users" value={o ? o.users.toLocaleString("en-US") : "–"}
                  note={o ? `Sign-up is ${o.registration_open ? "open" : "closed"}` : undefined} />
        <StatTile label="Jobs running" value={o ? o.active_jobs : "–"} note="queued or running now" />
        <StatTile label="Failed today" value={o ? o.failed_jobs_today : "–"}
                  note={o?.failed_jobs_today ? "see the failures below" : "nothing failed"}
                  tone={o?.failed_jobs_today ? "danger" : undefined} />
        <StatTile label="AI tokens today" value={tokensToday !== undefined ? compactTokens(tokensToday) : "–"}
                  note="all users, all providers" />
      </div>

      <Card title="AI tokens per day (UTC)" action={<span className="muted small">Last {CHART_DAYS} days · all providers</span>}>
        {usage.error ? <ErrorNotice error={usage.error} failed="Couldn't load the usage" />
          : usage.data ? <UsageChart rows={usage.data} days={CHART_DAYS} loading={usage.isFetching && usage.isPlaceholderData} />
          : <LoadingRows rows={5} />}
      </Card>

      <Card title="Typical tokens per action"
            action={<span className="small"><span className="muted">Last 30 days · </span>
              <Link to="/admin/ai" className="admin-link">Details</Link></span>}>
        {costs.error ? <ErrorNotice error={costs.error} failed="Couldn't load the action costs" />
          : costs.data ? <ActionCostTable actions={costs.data.actions} compact /> : <LoadingRows rows={4} />}
      </Card>

      <div className="admin-grid-2">
        <Card title="Budgets today" action={<Link to="/admin/ai" className="admin-link small">AI & usage</Link>}>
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
        </Card>
        <Card title="AI providers" action={<Link to="/admin/ai" className="admin-link small">Manage</Link>}>
          {o ? (
            <ul className="admin-list">
              {o.providers.map((p) => (
                <li key={p.provider}>
                  <span className="admin-cell-title">{p.provider}</span>
                  <span className="muted small hide-small">{p.model}</span>
                  <ProviderState state={p.state} />
                </li>
              ))}
            </ul>
          ) : <LoadingRows rows={3} />}
        </Card>
      </div>

      <div className="admin-grid-2">
        <Card title="Recent failures" action={<Link to="/admin/jobs?status=failed" className="admin-link small">All failed jobs</Link>}>
          {failed.data ? (
            failed.data.length ? (
              <ul className="admin-list admin-list-stacked">
                {failed.data.slice(0, 5).map((j) => (
                  <li key={j.id}>
                    <div>
                      <div className="admin-cell-title">{jobTitle(j)}</div>
                      <div className="admin-cell-sub">
                        <Link to={`/admin/users/${j.user_id}`} className="admin-link">{j.user_email}</Link> · #{j.id}
                      </div>
                    </div>
                    <time className="muted small nowrap" title={fullDate(j.created_at)}>{relativeDate(j.created_at)}</time>
                  </li>
                ))}
              </ul>
            ) : <Empty title="No failed jobs" />
          ) : <LoadingRows rows={4} />}
        </Card>
        <Card title="Recent admin activity" action={<Link to="/admin/activity" className="admin-link small">Activity log</Link>}>
          {actions.data ? <ActivityList actions={actions.data} compact /> : <LoadingRows rows={4} />}
        </Card>
      </div>
    </>
  );
}
