import { useQueryClient } from "@tanstack/react-query";
import { Activity, Bot, ChevronDown, Library, LayoutDashboard, ListChecks, LogOut, Menu as MenuIcon, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAdminLogout, useAdminMe, useAdminOverview } from "../api/queries";
import { Mark } from "../components/Logo";
import { Menu } from "../components/Menu";
import { initial } from "../lib/admin";
import "../styles/admin.css";

const NAV = [
  { to: "/admin", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/admin/users", label: "Users", icon: Users },
  { to: "/admin/jobs", label: "Jobs", icon: ListChecks },
  { to: "/admin/ai", label: "AI & usage", icon: Bot },
  { to: "/admin/activity", label: "Activity log", icon: Activity },
];

const isExpired = (error: unknown) => error instanceof ApiError && error.status === 401;

/** The admin panel's shell: the research app's own frame (sidebar on the canvas, the tab strip, the page as a white
 *  card), but its own accounts and login. Not logged in (or the admin session ended: 60 minutes unused, 12 hours
 *  after the login) -> the admin login page. */
export function AdminLayout() {
  const me = useAdminMe();
  const logout = useAdminLogout();
  const location = useLocation();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [menuOpenOn, setMenuOpenOn] = useState<string | null>(null);   // the phone menu closes on a new page
  const menuOpen = menuOpenOn === location.pathname;
  const here = `${location.pathname}${location.search}`;

  // any admin call answered 401 while the panel is open: the session ended -> log in again, then come back here
  useEffect(() => {
    const expired = () => {
      client.removeQueries({ queryKey: ["admin"] });
      navigate(`/admin/login?expired=1&next=${encodeURIComponent(here)}`, { replace: true });
    };
    const offQueries = client.getQueryCache().subscribe((event) => {
      if (event.type !== "updated" || event.query.queryKey[0] !== "admin" || !isExpired(event.query.state.error)) return;
      // the first "who am I" without a session is not an ended session: the render below sends that to the login
      if (event.query.queryKey[1] === "me" && event.query.state.data === undefined) return;
      expired();
    });
    const offMutations = client.getMutationCache().subscribe((event) => {
      if (event.type === "updated" && isExpired(event.mutation?.state.error)) expired();
    });
    return () => { offQueries(); offMutations(); };
  }, [client, navigate, here]);

  if (me.isPending) return <div className="admin-boot" aria-busy="true" aria-label="Loading the admin panel" />;
  if (isExpired(me.error)) return <Navigate to={`/admin/login?next=${encodeURIComponent(here)}`} replace />;
  if (me.error) {
    return (
      <div className="empty" role="alert">
        <strong>The admin panel can't reach the server</strong>
        {me.error.message}
        <button type="button" className="admin-btn" onClick={() => me.refetch()}>Try again</button>
      </div>
    );
  }

  const close = () => setMenuOpenOn(null);
  const page = NAV.find((n) => (n.end ? location.pathname === n.to || location.pathname === `${n.to}/`
    : location.pathname.startsWith(n.to))) ?? NAV[0];

  return (
    <div className="app">
      {menuOpen && <div className="backdrop" onClick={close} />}
      <nav className={menuOpen ? "sidebar open" : "sidebar"} aria-label="Admin">
        <Menu className="workspace" title="Admin" items={[
          { heading: me.data.email },
          { label: "Open Tracer", icon: Library, onSelect: () => navigate("/app") },
          { label: "Log out", icon: LogOut,
            onSelect: () => logout.mutate(undefined, { onSettled: () => navigate("/admin/login", { replace: true }) }) },
        ]}>
          <Mark size={18} />
          <span className="workspace-name">Tracer admin</span>
          <ChevronDown size={15} className="muted" />
        </Menu>

        <div className="side-nav">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end} className="nav-item" onClick={close}>
              <Icon size={17} aria-hidden="true" /> {label}
            </NavLink>
          ))}
        </div>

        <span className="admin-side-spacer" />
        <BlockedProviders />
        <div className="admin-side-me">
          <span className="admin-avatar" aria-hidden="true">{initial(me.data)}</span>
          <span className="admin-side-me-text">
            <span className="admin-side-me-email" title={me.data.email}>{me.data.email}</span>
            <span className="admin-side-me-role">Administrator</span>
          </span>
        </div>
      </nav>

      {/* the stage, as in the research app: a tab strip naming the page, then the page as a white card */}
      <div className="stage">
        <div className="tabs">
          <button className="menu-button" onClick={() => setMenuOpenOn(location.pathname)} aria-label="Menu">
            <MenuIcon size={18} />
          </button>
          <div className="tab active">
            <span className="tab-link"><page.icon size={15} /><span>{page.label}</span></span>
          </div>
        </div>
        <div className="cards">
          <main className="main pane">
            <div className="main-body"><div className="admin-page"><Outlet /></div></div>
          </main>
        </div>
      </div>
    </div>
  );
}

/** Like the research sidebar's warning: shown only while an AI provider is blocked by the circuit breaker. */
function BlockedProviders() {
  const overview = useAdminOverview();
  const blocked = (overview.data?.providers ?? []).filter((p) => p.state === "blocked");
  if (!blocked.length) return null;
  const all = blocked.length === overview.data?.providers.length;
  const tone = all ? "down" : "warn";
  return (
    <NavLink to="/admin/ai" className={`usage-meter llm-status ${tone} admin-side-status`} role={all ? "alert" : "status"}>
      <div className="llm-status-head">
        {all ? "Every AI provider is blocked" : `${blocked.length} AI provider${blocked.length > 1 ? "s" : ""} blocked`}
      </div>
      {blocked.map((p) => (
        <div key={p.provider} className="usage-provider llm-status-line">
          <span className={`usage-dot ${tone}`} aria-hidden="true" />
          <span>{p.provider}: {p.message}</span>
        </div>
      ))}
    </NavLink>
  );
}
