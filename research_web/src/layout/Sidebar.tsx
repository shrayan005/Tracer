import { CircleCheck, CircleX, ChevronDown, FolderClosed, FolderX, Gauge, Library, Loader2, LogOut, MessageSquare, PenSquare, Plug, Search } from "lucide-react";
import { useState } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import { Mark } from "../components/Logo";
import { Menu } from "../components/Menu";
import { SkeletonList } from "../components/Skeleton";
import { UsageMeter } from "../components/UsageMeter";
import { isActive, useChats, useJobs, useLlmStatus, useLogout, usePrefetchTopic, useTopics, useUsage } from "../api/queries";
import { compactTokens, jobTitle, relativeDate } from "../lib/format";
import { llmSummary } from "../lib/llmStatus";
import type { UserInfo } from "../api/types";

type Props = { user: UserInfo; open: boolean; onClose: () => void };

export function Sidebar({ user, open, onClose }: Props) {
  const [tab, setTab] = useState<"topics" | "chats" | "runs">("topics");
  const logout = useLogout();
  const navigate = useNavigate();
  const name = user.display_name || user.email.split("@")[0];

  return (
    <>
      {open && <div className="backdrop" onClick={onClose} />}
      <nav className={open ? "sidebar open" : "sidebar"}>
        {/* the workspace: your name, and a menu with your account */}
        <Menu className="workspace" title="Workspace" items={[
          { heading: user.email },
          { label: "Connected apps", icon: Plug, onSelect: () => { navigate("/app/connected-apps"); onClose(); } },
          { label: "Log out", icon: LogOut, onSelect: () => logout.mutate(undefined, { onSettled: () => navigate("/login") }) },
        ]}>
          <Mark size={18} />
          <span className="workspace-name">{name}'s workspace</span>
          <ChevronDown size={15} className="muted" />
        </Menu>

        <div className="side-nav">
          <NavLink to="/app/new" className="nav-item"><PenSquare size={17} /> New research</NavLink>
          <NavLink to="/app" end className="nav-item"><Library size={17} /> Library</NavLink>
          <NavLink to="/app/search" className="nav-item"><Search size={17} /> Search</NavLink>
        </div>

        <div className="side-tabs" role="tablist">
          {(["topics", "chats", "runs"] as const).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "side-tab active" : "side-tab"}
                    onClick={() => setTab(t)}>
              {t[0].toUpperCase() + t.slice(1)}
            </button>
          ))}
        </div>
        <div className="side-list">{tab === "topics" ? <TopicList /> : tab === "chats" ? <ChatList /> : <RunList />}</div>

        <LlmStatusItem />
        <UsageItem />
      </nav>
    </>
  );
}

/** Above "Usage": shown only while an AI provider is blocked by the backend's circuit breaker (a daily or
 *  per-minute limit, a rejected key or model), one line per blocked provider. All blocked -> a red warning,
 *  because new work then fails at once. Nothing while every provider is ok (or the status can't be read). */
function LlmStatusItem() {
  const status = useLlmStatus();
  const { severity, headline, blocked } = llmSummary(status.data);
  if (severity === "ok") return null;
  const tone = severity === "all" ? "down" : "warn";
  return (
    <div className={`usage-meter llm-status ${tone}`} role={severity === "all" ? "alert" : "status"}>
      <div className="llm-status-head">{headline}</div>
      {blocked.map((b) => (
        <div key={b.provider} className="usage-provider llm-status-line">
          <span className={`usage-dot ${tone}`} aria-hidden="true" />
          <span>{b.message}</span>
        </div>
      ))}
    </div>
  );
}

/** "Usage" at the bottom (like the screenshot): today's tokens at a glance; open it for the meter per provider. */
function UsageItem() {
  const usage = useUsage();
  return (
    <details className="side-usage">
      <summary className="nav-item">
        <Gauge size={17} /> Usage
        {usage.data && <span className="nav-note">{compactTokens(usage.data.tokens_today)} today</span>}
      </summary>
      <UsageMeter />
    </details>
  );
}

function TopicList() {
  const topics = useTopics();
  const jobs = useJobs();
  const prefetch = usePrefetchTopic();
  const running = (jobs.data ?? []).filter((j) => j.kind === "research" && isActive(j));

  if (topics.isPending) return <SkeletonList />;
  if (topics.error) return <div className="side-empty">{topics.error.message}</div>;
  return (
    <>
      {running.map((job) => (
        <NavLink key={`job-${job.id}`} to={`/app/new?job=${job.id}`} className="nav-item" title="Running">
          <Loader2 size={16} className="spin" />
          <span className="nav-label">{String(job.params.topic ?? "Research")}</span>
        </NavLink>
      ))}
      {topics.data.map((t) => (
        <NavLink key={t.id} to={`/app/topics/${t.id}`} className={t.has_results ? "nav-item" : "nav-item dim"}
                 title={`#${t.id} · ${t.query}${t.has_results ? "" : " (no results)"}`}
                 onMouseEnter={() => t.has_results && prefetch(t.id)}>
          {t.has_results ? <FolderClosed size={16} /> : <FolderX size={16} />}
          <span className="nav-label">{t.query}</span>
          {t.has_results && <span className="nav-count">{t.papers}</span>}
        </NavLink>
      ))}
      {!running.length && !topics.data.length && <div className="side-empty">No topics yet</div>}
    </>
  );
}

const KIND_NAMES: Record<string, string> = {
  research: "Research", analyze: "Analysis", index: "Prepare for questions", upload: "PDF upload", draft: "Draft",
};

/** Every run, newest first: what it was, whether it is running / done / failed, and when. */
function RunList() {
  const jobs = useJobs();
  if (jobs.isPending) return <SkeletonList />;
  if (!jobs.data?.length) return <div className="side-empty">No runs yet</div>;
  return (
    <>
      {jobs.data.map((job) => {
        const active = isActive(job);
        const state = active ? (job.status === "queued" ? "Waiting" : "Running")
          : job.status === "failed" ? "Failed" : relativeDate(job.finished_at ?? job.created_at);
        return (
          <NavLink key={job.id} to={`/app/new?job=${job.id}`} className={`nav-item run-item run-${job.status}`}
                   title={`${jobTitle(job)} (${job.status})`}>
            {active ? <Loader2 size={15} className="spin" />
              : job.status === "failed" ? <CircleX size={15} className="run-icon-failed" />
              : <CircleCheck size={15} className="run-icon-done" />}
            <span className="run-text">
              <span className="nav-label">{jobTitle(job)}</span>
              <span className="run-meta">{KIND_NAMES[job.kind] ?? job.kind} · {state}</span>
            </span>
          </NavLink>
        );
      })}
    </>
  );
}

function ChatList() {
  const chats = useChats();
  if (chats.isPending) return <SkeletonList />;
  if (!chats.data?.length) return <div className="side-empty">No chats yet: open a topic and use “Ask”</div>;
  return (
    <>
      {chats.data.map((c) => (
        <NavLink key={c.id} to={`/app/topics/${c.topic_id}?view=ask&chat=${c.id}`} className="nav-item" title={c.title}>
          <MessageSquare size={16} />
          <span className="nav-label">{c.title}</span>
        </NavLink>
      ))}
    </>
  );
}
