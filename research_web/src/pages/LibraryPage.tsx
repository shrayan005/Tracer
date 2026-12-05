import { Check, FolderClosed, FolderX, Plus, Search, ListChecks, MessageSquareText } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { usePrefetchTopic, useTopics } from "../api/queries";
import { PageHeader } from "../layout/PageHeader";
import { SkeletonRows } from "../components/Skeleton";
import { capitalize, relativeDate } from "../lib/format";

const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

/** All your topics, as a table (like the file list in the screenshot). */
export function LibraryPage() {
  const topics = useTopics();
  const navigate = useNavigate();
  const prefetch = usePrefetchTopic();

  return (
    <>
      <PageHeader title="Library" />
      <div className="main-body">
        <div className="library">
        <div className="library-head">
          <div>
            <h1 className="library-title">Your topics</h1>
            <p className="library-sub">
              {topics.data?.length ? `${topics.data.length} topic${topics.data.length === 1 ? "" : "s"} · ` : ""}Each topic is a
              set of papers Tracer found, read and connected for one research question.
            </p>
          </div>
          {!!topics.data?.length && <Link to="/app/new" className="primary-button library-new"><Plus size={16} /> New research</Link>}
        </div>
        {topics.isPending && <SkeletonRows rows={6} columns={4} />}
        {topics.error && <div className="empty"><strong>Couldn't load your topics</strong>{topics.error.message}</div>}
        {topics.data?.length === 0 && (
          <div className="library-empty">
            <FolderClosed size={22} className="library-empty-icon" aria-hidden="true" />
            <h2>No topics yet</h2>
            <p>Type a research question and Tracer builds your first topic, usually in 2–5 minutes.</p>
            <ol className="library-empty-steps">
              <li><Search size={15} aria-hidden="true" /> Finds papers in the academic databases</li>
              <li><ListChecks size={15} aria-hidden="true" /> Reads them and keeps the most relevant</li>
              <li><MessageSquareText size={15} aria-hidden="true" /> You ask questions and write drafts, every claim cited</li>
            </ol>
            <Link to="/app/new" className="primary-button library-new"><Plus size={16} /> Start your first topic</Link>
          </div>
        )}
        {!!topics.data?.length && (
          <table className="table table-soft library-table">
            <thead>
              <tr><th>Topic</th><th className="hide-small">Field</th><th className="num">Papers</th>
                <th className="hide-small">Analysed</th><th className="hide-small">Added</th></tr>
            </thead>
            <tbody>
              {topics.data.map((t) => {
                const open = () => t.has_results && navigate(`/app/topics/${t.id}`);
                return (
                  <tr key={t.id} className={t.has_results ? "row-link" : "row-dim"} tabIndex={t.has_results ? 0 : -1}
                      onMouseEnter={() => t.has_results && prefetch(t.id)} onClick={open}
                      onKeyDown={(e) => { if (e.key === "Enter") open(); }}>
                    <td>
                      <div className="name">
                        {t.has_results ? <FolderClosed size={16} /> : <FolderX size={16} className="muted" />}
                        <span>{t.query}</span>
                        <span className="muted topic-id">#{t.id}</span>
                      </div>
                    </td>
                    <td className="muted hide-small nowrap">{t.field ? capitalize(t.field.replace(/_/g, " ")) : "—"}</td>
                    <td className="num nowrap">{t.has_results ? t.papers : <span className="muted">no results</span>}</td>
                    <td className="hide-small">{t.analysed ? <span className="yes-mark"><Check size={14} /> Yes</span> : <span className="muted">—</span>}</td>
                    <td className="muted nowrap hide-small" title={date.format(new Date(t.created_at))}>{relativeDate(t.created_at)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        </div>
      </div>
    </>
  );
}
