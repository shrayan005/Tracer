import { useSearchParams } from "react-router-dom";
import { type AdminJobFilter, useAdminJobs, useAdminUsers } from "../../api/queries";
import { AdminHeader, Card, LoadingRows } from "../../components/admin/AdminParts";
import { JobsTable } from "../../components/admin/AdminTables";
import { ErrorNotice } from "../../components/ErrorNotice";

const FILTERS: [AdminJobFilter, string][] = [
  ["all", "All"], ["failed", "Failed"], ["running", "Running"], ["queued", "Queued"], ["done", "Done"],
];

/** Every user's jobs, newest first. The filters (status, user) are in the URL, so a filtered list can be linked. */
export function JobsPage() {
  const [params, setParams] = useSearchParams();
  const filter = (FILTERS.find(([f]) => f === params.get("status"))?.[0] ?? "all") as AdminJobFilter;
  const userParam = params.get("user");
  const userId = userParam && Number.isFinite(Number(userParam)) ? Number(userParam) : null;
  const jobs = useAdminJobs(filter, userId);
  const users = useAdminUsers();
  const set = (key: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value && value !== "all") next.set(key, value); else next.delete(key);
    setParams(next, { replace: true });
  };

  return (
    <>
      <AdminHeader title="Jobs" sub="Research, uploads, drafts and ideas of every user, newest first. Open a row for its timeline." />
      <div className="admin-toolbar">
        <div className="admin-segmented" role="group" aria-label="Show jobs">
          {FILTERS.map(([f, label]) => (
            <button key={f} type="button" aria-pressed={filter === f} className={filter === f ? "active" : undefined}
                    onClick={() => set("status", f)}>
              {label}
            </button>
          ))}
        </div>
        <label className="admin-select">
          <span className="sr-only">User</span>
          <select value={userId ?? ""} onChange={(e) => set("user", e.target.value || null)} aria-label="Filter by user">
            <option value="">All users</option>
            {users.data?.map((u) => <option key={u.id} value={u.id}>{u.email}</option>)}
          </select>
        </label>
        {jobs.data && <span className="muted small">{jobs.data.length === 100 ? "latest 100" : `${jobs.data.length} jobs`}</span>}
      </div>
      <Card className={jobs.isPlaceholderData ? "is-loading" : undefined}>
        {jobs.error ? <ErrorNotice error={jobs.error} failed="Couldn't load the jobs" />
          : jobs.data ? <JobsTable jobs={jobs.data} /> : <LoadingRows rows={6} />}
      </Card>
    </>
  );
}
