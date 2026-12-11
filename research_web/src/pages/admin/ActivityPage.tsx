import { Search } from "lucide-react";
import { useState } from "react";
import { useAdminActions } from "../../api/queries";
import { AdminHeader, Card, Empty, LoadingRows } from "../../components/admin/AdminParts";
import { ActivityList } from "../../components/admin/AdminTables";
import { ErrorNotice } from "../../components/ErrorNotice";
import { actionText } from "../../lib/admin";

/** Every change an admin made (from this panel or the server's CLI), newest first. Never edited or deleted. */
export function ActivityPage() {
  const actions = useAdminActions(500);
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const shown = actions.data?.filter((a) => !q || `${actionText(a)} ${a.detail ?? ""}`.toLowerCase().includes(q)) ?? [];

  return (
    <>
      <AdminHeader title="Activity log" sub="Who changed what, to whom, and when: locks, sign-outs, retries, unblocks and admin accounts." />
      <div className="admin-toolbar">
        <label className="admin-search">
          <Search size={15} aria-hidden="true" />
          <input type="search" placeholder="Search the log" aria-label="Search the log" value={query}
                 onChange={(e) => setQuery(e.target.value)} />
        </label>
      </div>
      <Card>
        {actions.error ? <ErrorNotice error={actions.error} failed="Couldn't load the log" />
          : !actions.data ? <LoadingRows rows={6} />
          : q && !shown.length ? <Empty title="Nothing matches" />
          : <ActivityList actions={shown} />}
      </Card>
    </>
  );
}
