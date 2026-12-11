import { useState } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { ApiError } from "../api/client";
import { useMe, useRefreshWhenJobsFinish } from "../api/queries";
import { TopicTabs } from "../components/TopicTabs";
import { claimOpenTopics } from "../lib/openTopics";
import { ErrorBoundary } from "./ErrorBoundary";
import { Sidebar } from "./Sidebar";

/** What a page shows in the right-hand panel (null = no panel). Pages set it through the outlet context. */
export type PanelContent = React.ReactNode | null;
export type LayoutContext = { setPanel: (content: PanelContent) => void; openMenu: () => void };

/** The 3 panes. Every page inside needs a login: no session -> the login page (and back here after). */
export function AppLayout() {
  const me = useMe();
  const location = useLocation();
  const [panel, setPanel] = useState<PanelContent>(null);
  const [menuOpen, setMenuOpen] = useState(false);

  // close the phone menu after navigating (adjusted while rendering: no extra render pass from an effect)
  const [menuPath, setMenuPath] = useState(location.pathname);
  if (menuPath !== location.pathname) {
    setMenuPath(location.pathname);
    setMenuOpen(false);
  }

  if (me.isPending) return null; // a split second on first load; avoids a flash of the login page
  if (me.error instanceof ApiError && me.error.status === 401) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  if (me.error) return <div className="empty"><strong>Can't reach the server</strong>{me.error.message}</div>;
  claimOpenTopics(me.data.id); // another user's saved tabs are dropped before the tab strip renders

  return (
    <div className="app">
      <Sidebar user={me.data} open={menuOpen} onClose={() => setMenuOpen(false)} />
      {/* the stage: the tab strip on top, then the page as a white card (and the panel as a second card) */}
      <div className="stage">
        <TopicTabs onMenu={() => setMenuOpen(true)} />
        <div className="cards">
          <main className="main pane">
            <ErrorBoundary resetKey={location.pathname}>
              <Outlet context={{ setPanel, openMenu: () => setMenuOpen(true) } satisfies LayoutContext} />
            </ErrorBoundary>
          </main>
          {panel && <aside className="panel pane">{panel}</aside>}
        </div>
      </div>
      <JobWatcher />
    </div>
  );
}

/** Rendered only when logged in (no 401 noise): refreshes things when a run finishes. */
function JobWatcher() {
  useRefreshWhenJobsFinish();
  return null;
}
