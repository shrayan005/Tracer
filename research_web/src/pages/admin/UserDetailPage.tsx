import { ArrowLeft, Lock, LockOpen, LogOut, Plug } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { useAdminDisconnectApp, useAdminUser, useEndUserSessions, useSetUserActive } from "../../api/queries";
import type { AdminUser, ConnectedApp } from "../../api/types";
import { AccountStatus, AdminHeader, Card, Empty, LoadingRows, Meter, StatTile } from "../../components/admin/AdminParts";
import { fullDate, JobsTable } from "../../components/admin/AdminTables";
import { useConfirm } from "../../components/admin/ConfirmDialog";
import { ErrorNotice } from "../../components/ErrorNotice";
import { useToast } from "../../components/Toast";
import { initial } from "../../lib/admin";
import { compactTokens, relativeDate } from "../../lib/format";

/** One research account: who they are, what they used today, their apps and jobs, and the actions on them. */
export function UserDetailPage() {
  const id = Number(useParams().userId);
  const detail = useAdminUser(id);
  const back = <Link to="/admin/users" className="admin-link"><ArrowLeft size={14} /> Users</Link>;

  if (detail.error) return <><AdminHeader title="User" back={back} /><ErrorNotice error={detail.error} failed="Couldn't load the user" /></>;
  if (!detail.data) return <><AdminHeader title="User" back={back} /><LoadingRows rows={6} /></>;
  const { user, jobs, apps, providers, daily_budget: budget } = detail.data;
  const share = budget ? Math.min(1, user.tokens_today / budget) : null;

  return (
    <>
      <AdminHeader
        back={back}
        title={
          <span className="admin-user admin-user-big">
            <span className="admin-avatar admin-avatar-big" aria-hidden="true">{initial(user)}</span>
            <span>{user.email}</span>
            <AccountStatus active={user.is_active} />
          </span>
        }
        sub={<>{user.display_name ? `${user.display_name} · ` : ""}Joined {fullDate(user.created_at)} · signs in with{" "}
          {[user.has_password && "a password", user.has_google && "Google"].filter(Boolean).join(" and ") || "nothing yet"}</>}
        actions={<UserActions user={user} />}
      />

      <div className="admin-stats admin-stats-3">
        <StatTile label="AI tokens today" value={compactTokens(user.tokens_today)}
                  note={budget ? `of ${compactTokens(budget)} daily budget` : "no daily budget"}
                  tone={share !== null && share >= 1 ? "danger" : share !== null && share >= 0.8 ? "warn" : undefined} />
        <StatTile label="Connected apps" value={apps.length} note={apps.length ? "can act as this user" : "none"} />
        <StatTile label="Jobs" value={user.jobs} note={user.last_job_at ? `last ${relativeDate(user.last_job_at)}` : "none yet"} />
      </div>
      {share !== null && (
        <div className="admin-budget-line">
          <Meter share={share} level={share >= 1 ? "full" : share >= 0.8 ? "high" : ""} label="Daily budget used" />
        </div>
      )}

      <div className="admin-grid-2">
        <Card title="Providers today">
          {providers.length ? (
            <ul className="admin-list admin-list-stacked">
              {providers.map((p) => (
                <li key={p.provider}>
                  <div>
                    <div className="admin-cell-title">{p.provider}</div>
                    {p.last_error && <div className="admin-cell-sub" title={p.last_error}>Last failure: {p.last_error.slice(0, 90)}</div>}
                  </div>
                  <span className="nowrap small">
                    {compactTokens(p.tokens)} tokens · {p.ok_calls} ok
                    {p.failed_calls > 0 && <span className="admin-bad"> · {p.failed_calls} failed</span>}
                  </span>
                </li>
              ))}
            </ul>
          ) : <Empty title="No AI calls today" />}
        </Card>
        <Card title="Connected apps">
          <AppsList userId={user.id} apps={apps} />
        </Card>
      </div>

      <Card title="Recent jobs" action={<Link to={`/admin/jobs?user=${user.id}`} className="admin-link small">All jobs of this user</Link>}>
        <JobsTable jobs={jobs} showUser={false} />
      </Card>
    </>
  );
}

function UserActions({ user }: { user: AdminUser }) {
  const setActive = useSetUserActive();
  const signOut = useEndUserSessions();
  const [dialog, confirm] = useConfirm();
  const toast = useToast();

  const onLock = async () => {
    const ok = await confirm({
      title: `Lock ${user.email}?`,
      body: "They are signed out at once. Their API calls and connected MCP apps stop working until you unlock the account. Their topics and papers are kept.",
      confirm: "Lock account",
      danger: true,
    });
    if (ok) setActive.mutate({ id: user.id, active: false }, { onSuccess: () => toast(`${user.email} locked`) });
  };
  const onUnlock = async () => {
    const ok = await confirm({ title: `Unlock ${user.email}?`, body: "They can sign in again.", confirm: "Unlock account" });
    if (ok) setActive.mutate({ id: user.id, active: true }, { onSuccess: () => toast(`${user.email} unlocked`) });
  };
  const onSignOut = async () => {
    const ok = await confirm({
      title: `Sign ${user.email} out everywhere?`,
      body: "Every browser session ends; they can sign in again. Connected MCP apps keep working (disconnect them below).",
      confirm: "Sign out",
    });
    if (ok) signOut.mutate(user.id, { onSuccess: () => toast(`${user.email} signed out everywhere`) });
  };

  return (
    <>
      {dialog}
      {(setActive.error || signOut.error) && <ErrorNotice error={(setActive.error ?? signOut.error)!} failed="Couldn't do that" />}
      {user.is_active && (
        <button type="button" className="admin-btn" disabled={signOut.isPending} onClick={onSignOut}>
          <LogOut size={15} /> Sign out everywhere
        </button>
      )}
      {user.is_active ? (
        <button type="button" className="admin-btn admin-btn-danger-outline" disabled={setActive.isPending} onClick={onLock}>
          <Lock size={15} /> Lock account
        </button>
      ) : (
        <button type="button" className="admin-btn admin-btn-primary" disabled={setActive.isPending} onClick={onUnlock}>
          <LockOpen size={15} /> Unlock account
        </button>
      )}
    </>
  );
}

function AppsList({ userId, apps }: { userId: number; apps: ConnectedApp[] }) {
  const disconnect = useAdminDisconnectApp();
  const [dialog, confirm] = useConfirm();
  const toast = useToast();
  if (!apps.length) return <Empty title="No connected apps">MCP clients the user allowed (Claude, ChatGPT…) appear here.</Empty>;

  const onDisconnect = async (app: ConnectedApp) => {
    const name = app.name ?? "this app";
    const ok = await confirm({
      title: `Disconnect ${name}?`,
      body: "Every token it holds stops at once. The user can connect it again by allowing it.",
      confirm: "Disconnect",
      danger: true,
    });
    if (ok) disconnect.mutate({ userId, clientId: app.client_id }, { onSuccess: () => toast(`${name} disconnected`) });
  };

  return (
    <>
      {dialog}
      {disconnect.error && <ErrorNotice error={disconnect.error} failed="Couldn't disconnect" />}
      <ul className="admin-list admin-list-stacked">
        {apps.map((app) => (
          <li key={app.client_id}>
            <div className="admin-user">
              <Plug size={15} aria-hidden="true" className="muted" />
              <div>
                <div className="admin-cell-title">{app.name ?? "An app with no name"}</div>
                <div className="admin-cell-sub">connected {relativeDate(app.connected_at)} · active {relativeDate(app.last_active_at)}</div>
              </div>
            </div>
            <button type="button" className="admin-btn admin-btn-sm" disabled={disconnect.isPending} onClick={() => onDisconnect(app)}>
              Disconnect
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}
