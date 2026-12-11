import { ChevronRight, Search } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAdminUsers } from "../../api/queries";
import { AccountStatus, AdminHeader, Card, Empty, LoadingRows } from "../../components/admin/AdminParts";
import { fullDate } from "../../components/admin/AdminTables";
import { ErrorNotice } from "../../components/ErrorNotice";
import { filterUsers, initial, type UserFilter } from "../../lib/admin";
import { compactTokens, relativeDate } from "../../lib/format";

const FILTERS: [UserFilter, string][] = [["all", "All"], ["active", "Active"], ["locked", "Locked"]];

/** Every research account: search, filter, and open one for its jobs, apps and actions. */
export function UsersPage() {
  const users = useAdminUsers();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const query = params.get("q") ?? "";
  const filter = (FILTERS.find(([f]) => f === params.get("status"))?.[0] ?? "all") as UserFilter;
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value && value !== "all") next.set(key, value); else next.delete(key);
    setParams(next, { replace: true });
  };
  const shown = users.data ? filterUsers(users.data, query, filter) : [];
  const locked = users.data?.filter((u) => !u.is_active).length ?? 0;

  return (
    <>
      <AdminHeader title="Users"
                   sub={users.data ? `${users.data.length} research accounts${locked ? ` · ${locked} locked` : ""}` : "Research accounts"} />
      <div className="admin-toolbar">
        <label className="admin-search">
          <Search size={15} aria-hidden="true" />
          <input type="search" placeholder="Search by email or name" aria-label="Search users" value={query}
                 onChange={(e) => set("q", e.target.value)} />
        </label>
        <div className="admin-segmented" role="group" aria-label="Show users">
          {FILTERS.map(([f, label]) => (
            <button key={f} type="button" aria-pressed={filter === f} className={filter === f ? "active" : undefined}
                    onClick={() => set("status", f)}>
              {label}
            </button>
          ))}
        </div>
      </div>

      <Card>
        {users.error ? <ErrorNotice error={users.error} failed="Couldn't load the users" />
          : !users.data ? <LoadingRows rows={6} />
          : !shown.length ? <Empty title="No users match">Try another search or filter.</Empty>
          : (
            <div className="admin-table-wrap">
              <table className="admin-table admin-table-click">
                <thead>
                  <tr>
                    <th>User</th><th className="hide-small">Sign-in</th><th className="num">AI today</th>
                    <th className="num hide-small">Jobs</th><th className="hide-small">Joined</th><th>Status</th>
                    <th className="admin-col-toggle" aria-label="Open" />
                  </tr>
                </thead>
                <tbody>
                  {shown.map((u) => (
                    <tr key={u.id} onClick={() => navigate(`/admin/users/${u.id}`)}>
                      <td>
                        <div className="admin-user">
                          <span className="admin-avatar" aria-hidden="true">{initial(u)}</span>
                          <span>
                            <Link to={`/admin/users/${u.id}`} className="admin-cell-title admin-row-link"
                                  onClick={(e) => e.stopPropagation()}>{u.email}</Link>
                            {u.display_name && <span className="admin-cell-sub">{u.display_name}</span>}
                          </span>
                        </div>
                      </td>
                      <td className="hide-small muted">
                        {[u.has_password && "Password", u.has_google && "Google"].filter(Boolean).join(" + ") || "None"}
                      </td>
                      <td className="num">
                        {compactTokens(u.tokens_today)}
                      </td>
                      <td className="num hide-small">
                        {u.jobs}
                        {u.last_job_at && <span className="admin-cell-sub">last {relativeDate(u.last_job_at)}</span>}
                      </td>
                      <td className="hide-small muted nowrap" title={fullDate(u.created_at)}>{relativeDate(u.created_at)}</td>
                      <td><AccountStatus active={u.is_active} /></td>
                      <td className="admin-col-toggle muted"><ChevronRight size={16} aria-hidden="true" /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </Card>
    </>
  );
}
