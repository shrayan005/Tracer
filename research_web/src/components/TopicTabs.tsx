import { FolderOpen, Library, Menu, PenSquare, Plus, Search, X } from "lucide-react";
import { Link, NavLink, useLocation, useMatch, useNavigate } from "react-router-dom";
import { useOpenTopics } from "../lib/openTopics";

/** The strip above the page card, on EVERY page: the open topics as tabs, the page you are on (if it is not
 *  a topic) as a tab of its own, and "+" for a new research. */
export function TopicTabs({ onMenu }: { onMenu: () => void }) {
  const { topics, close } = useOpenTopics();
  const navigate = useNavigate();
  const match = useMatch("/app/topics/:topicId/*");
  const activeId = match ? Number(match.params.topicId) : null;
  const page = currentPage(useLocation().pathname);

  const closeTab = (id: number) => {
    const index = topics.findIndex((t) => t.id === id);
    close(id);
    if (id !== activeId) return;
    const next = topics[index + 1] ?? topics[index - 1];          // the neighbour, like a browser
    navigate(next && next.id !== id ? `/app/topics/${next.id}` : "/app");
  };

  return (
    <div className="tabs">
      <button className="menu-button" onClick={onMenu} aria-label="Menu"><Menu size={18} /></button>
      {topics.map((t) => (
        <div key={t.id} className={t.id === activeId ? "tab active" : "tab"}>
          <NavLink to={`/app/topics/${t.id}`} className="tab-link" title={t.title}>
            <FolderOpen size={15} /><span>{t.title}</span>
          </NavLink>
          <button className="tab-close" aria-label={`Close ${t.title}`} onClick={() => closeTab(t.id)}>
            <X size={14} />
          </button>
        </div>
      ))}
      {page && (
        <div className="tab active">
          <span className="tab-link"><page.icon size={15} /><span>{page.title}</span></span>
        </div>
      )}
      <Link to="/app/new" className="tab-add" title="New research" aria-label="New research"><Plus size={16} /></Link>
    </div>
  );
}

/** Pages that are not a topic still get a tab, so the strip always shows where you are. */
function currentPage(pathname: string) {
  if (pathname.startsWith("/app/topics/")) return null;
  if (pathname.startsWith("/app/new")) return { title: "New research", icon: PenSquare };
  if (pathname.startsWith("/app/search")) return { title: "Search", icon: Search };
  if (pathname === "/app" || pathname === "/app/") return { title: "Library", icon: Library };
  return null;
}
