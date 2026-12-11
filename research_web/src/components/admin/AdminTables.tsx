// The admin panel's tables, shared by its pages: jobs (with timeline + retry), providers (with unblock), spend, log.
import { ChevronDown, ChevronRight, RotateCcw } from "lucide-react";
import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { useAdminJobTimeline, useAdminRetryJob, useAdminUnblock } from "../../api/queries";
import type { AdminAction, AdminJob, AdminOverview, PurposeSpend } from "../../api/types";
import { actionText, isRestrictive } from "../../lib/admin";
import { compactTokens, jobTitle, relativeDate } from "../../lib/format";
import { ErrorNotice } from "../ErrorNotice";
import { TimelineView } from "../JobTimeline";
import { useToast } from "../Toast";
import { Empty, JobStatus, ProviderState } from "./AdminParts";
import { useConfirm } from "./ConfirmDialog";

const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
export const fullDate = (iso: string) => when.format(new Date(iso));

const KINDS: Record<string, string> = {
  research: "Research", analyze: "Analysis", index: "Prepare", upload: "PDF upload", draft: "Draft", ideas: "Ideas",
};

/** Jobs, newest first. A row opens to its timeline (finished jobs) and its full error; failed jobs can be retried
 *  (as their owner). `showUser`: a column with the owner, linking to their page. */
export function JobsTable({ jobs, showUser = true }: { jobs: AdminJob[]; showUser?: boolean }) {
  const [open, setOpen] = useState<number | null>(null);
  const retry = useAdminRetryJob();
  const [dialog, confirm] = useConfirm();
  const toast = useToast();

  const onRetry = async (job: AdminJob) => {
    const ok = await confirm({
      title: `Retry job #${job.id}?`,
      body: <>A new job starts for <b>{job.user_email}</b> with the same request. It counts toward their daily AI
        budget, exactly as if they had clicked Retry.</>,
      confirm: "Start again",
    });
    if (ok) retry.mutate(job.id, { onSuccess: (j) => toast(`Job #${j.id} queued for ${j.user_email}`) });
  };

  if (!jobs.length) return <Empty title="No jobs here">Jobs appear when users start research, uploads or drafts.</Empty>;
  const columns = showUser ? 6 : 5;
  return (
    <>
      {dialog}
      {retry.error && <ErrorNotice error={retry.error} failed="Couldn't retry the job" />}
      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th className="admin-col-toggle" aria-label="Details" /><th>Job</th>{showUser && <th>User</th>}<th>Status</th>
              <th className="num hide-small">Tokens</th><th>Started</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => {
              const isOpen = open === job.id;
              return (
                <Fragment key={job.id}>
                  <tr className={isOpen ? "is-open" : undefined}>
                    <td className="admin-col-toggle">
                      <button type="button" className="admin-icon-btn" aria-expanded={isOpen}
                              aria-label={`${isOpen ? "Hide" : "Show"} details of job ${job.id}`}
                              onClick={() => setOpen(isOpen ? null : job.id)}>
                        {isOpen ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                      </button>
                    </td>
                    <td>
                      <div className="admin-cell-title">{jobTitle(job)}</div>
                      <div className="admin-cell-sub">
                        #{job.id} · {KINDS[job.kind] ?? job.kind}{job.retry_of ? ` · retry of #${job.retry_of}` : ""}
                      </div>
                    </td>
                    {showUser && <td><Link to={`/admin/users/${job.user_id}`} className="admin-link">{job.user_email}</Link></td>}
                    <td>
                      <div className="admin-status-cell">
                        <JobStatus status={job.status} />
                        {job.status === "failed" && (
                          <button type="button" className="admin-btn admin-btn-sm" disabled={retry.isPending}
                                  onClick={() => onRetry(job)}>
                            <RotateCcw size={13} /> Retry
                          </button>
                        )}
                      </div>
                    </td>
                    <td className="num hide-small">{compactTokens(job.tokens ?? 0)}</td>
                    <td className="nowrap muted" title={fullDate(job.created_at)}>{relativeDate(job.started_at ?? job.created_at)}</td>
                  </tr>
                  {isOpen && (
                    <tr className="admin-row-detail">
                      <td colSpan={columns}><JobDetail job={job} /></td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function JobDetail({ job }: { job: AdminJob }) {
  const finished = job.status === "done" || job.status === "failed";
  const timeline = useAdminJobTimeline(job.id, finished);
  return (
    <div className="admin-job-detail">
      {job.error && <p className="admin-job-error"><b>Error:</b> {job.error}</p>}
      <p className="admin-cell-sub">
        Created {fullDate(job.created_at)}
        {job.finished_at && <> · finished {fullDate(job.finished_at)}</>}
        {job.topic_id && <> · topic #{job.topic_id}</>}
      </p>
      {!finished ? <p className="muted small">The timeline appears when the job has finished.</p>
        : timeline.isPending ? <p className="muted small">Loading the timeline…</p>
        : timeline.error ? <p className="error">{timeline.error.message}</p>
        : !timeline.data.summary ? <p className="muted small">No timeline for this job (it ran before timelines were recorded).</p>
        : <TimelineView timeline={timeline.data} />}
    </div>
  );
}

/** Each AI provider: working or blocked by the circuit breaker, with Unblock (and Unblock all when several are). */
export function ProvidersTable({ providers }: { providers: AdminOverview["providers"] }) {
  const unblock = useAdminUnblock();
  const [dialog, confirm] = useConfirm();
  const toast = useToast();
  const blocked = providers.filter((p) => p.state === "blocked");

  const onUnblock = async (provider: string | null) => {
    const ok = await confirm({
      title: provider ? `Unblock ${provider}?` : "Unblock every provider?",
      body: "This only forgets the block. A provider that is still over its limit is blocked again by its next failure.",
      confirm: "Unblock",
    });
    if (ok) unblock.mutate(provider, { onSuccess: () => toast(provider ? `${provider} unblocked` : "All providers unblocked") });
  };

  return (
    <>
      {dialog}
      {unblock.error && <ErrorNotice error={unblock.error} failed="Couldn't unblock" />}
      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead><tr><th>Provider</th><th className="hide-small">Model</th><th>State</th><th className="admin-col-actions">
            {blocked.length > 1 && (
              <button type="button" className="admin-btn admin-btn-sm" disabled={unblock.isPending} onClick={() => onUnblock(null)}>
                Unblock all
              </button>
            )}
          </th></tr></thead>
          <tbody>
            {providers.map((p) => (
              <tr key={p.provider}>
                <td className="admin-cell-title">{p.provider}</td>
                <td className="muted hide-small">{p.model}</td>
                <td>
                  <ProviderState state={p.state} />
                  {p.state === "blocked" && <div className="admin-cell-sub">{p.message}</div>}
                </td>
                <td className="admin-col-actions">
                  {p.state === "blocked" && (
                    <button type="button" className="admin-btn admin-btn-sm" disabled={unblock.isPending}
                            onClick={() => onUnblock(p.provider)}>
                      Unblock
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

/** AI use per purpose and provider, most tokens first, with a total row. Tokens only, no dollars. */
export function SpendTable({ spend }: { spend: PurposeSpend[] }) {
  if (!spend.length) return <Empty title="No AI calls in this period" />;
  const total = spend.reduce((s, r) => ({ calls: s.calls + r.calls, failed: s.failed + r.failed,
                                          tokens: s.tokens + r.tokens }),
                             { calls: 0, failed: 0, tokens: 0 });
  return (
    <div className="admin-table-wrap">
      <table className="admin-table admin-table-numbers">
        <thead>
          <tr><th>Purpose</th><th>Provider</th><th className="num">Calls</th><th className="num">Failed</th>
            <th className="num">Tokens</th></tr>
        </thead>
        <tbody>
          {spend.map((s) => (
            <tr key={`${s.purpose}/${s.provider}`}>
              <td className="admin-cell-title">{s.purpose}</td>
              <td className="muted">{s.provider}</td>
              <td className="num">{s.calls.toLocaleString("en-US")}</td>
              <td className={s.failed ? "num admin-bad" : "num muted"}>{s.failed}</td>
              <td className="num">{s.tokens.toLocaleString("en-US")}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr>
            <td colSpan={2}>Total</td><td className="num">{total.calls.toLocaleString("en-US")}</td>
            <td className="num">{total.failed}</td><td className="num">{total.tokens.toLocaleString("en-US")}</td>
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

/** The admin log: who changed what, to whom, when. `compact`: no detail column (the dashboard). */
export function ActivityList({ actions, compact = false }: { actions: AdminAction[]; compact?: boolean }) {
  if (!actions.length) return <Empty title="No admin activity yet">Locks, unblocks, retries and admin changes appear here.</Empty>;
  return (
    <ul className={compact ? "admin-activity compact" : "admin-activity"}>
      {actions.map((a) => (
        <li key={a.id}>
          <span className={isRestrictive(a.action) ? "admin-activity-dot warn" : "admin-activity-dot"} aria-hidden="true" />
          <div className="admin-activity-text">
            <span>{actionText(a)}</span>
            {!compact && a.detail && <span className="admin-cell-sub">{a.detail}</span>}
          </div>
          <time className="muted nowrap" dateTime={a.created_at} title={fullDate(a.created_at)}>{relativeDate(a.created_at)}</time>
        </li>
      ))}
    </ul>
  );
}
