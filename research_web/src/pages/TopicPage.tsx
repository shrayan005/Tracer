import { Library, Loader2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useOutletContext, useParams, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { isActive, useAnalyze, useJobs, useTopic, useUploads } from "../api/queries";
import { PaperPanel } from "../components/PaperPanel";
import { PaperTable } from "../components/PaperTable";
import { AskView } from "../components/ask/AskView";
import { SkeletonRows } from "../components/Skeleton";
import type { Citation } from "../api/types";
import { ConnectionsView, GapsView, OverviewView } from "../components/ReportViews";
import { UploadPanel } from "../components/UploadPanel";
import { UploadsView } from "../components/UploadsView";
import { WriteView } from "../components/write/WriteView";
import type { LayoutContext } from "../layout/AppLayout";
import { PageHeader } from "../layout/PageHeader";
import { useOpenTopics } from "../lib/openTopics";

const VIEWS = ["papers", "connections", "gaps", "overview", "ask", "write", "uploads"] as const;
type View = (typeof VIEWS)[number];

/** One topic: tabs of open topics, its views (incl. your own uploaded PDFs), and the selected paper in the right panel.
 *  Everything comes from ONE request (GET /api/topics/{id}); switching views and papers is instant. */
export function TopicPage() {
  const params = useParams();
  const id = Number(params.topicId);
  const rank = params.rank ? Number(params.rank) : null;
  const uploadId = params.paperId ? Number(params.paperId) : null;          // one of your PDFs (its paper id)
  const [search, setSearch] = useSearchParams();
  const view: View = VIEWS.includes(search.get("view") as View) ? (search.get("view") as View) : "papers";
  const navigate = useNavigate();
  const { setPanel } = useOutletContext<LayoutContext>();
  const { open, close } = useOpenTopics();
  const topic = useTopic(id);
  const report = topic.data;
  const uploads = useUploads(id, { follow: true });     // the ONE live stream of this topic's PDFs being read

  useEffect(() => { if (report) open({ id: report.topic_id, title: report.topic }); }, [report, open]);

  const suffix = search.toString() ? `?${search}` : "";          // keep the view (and the open chat)
  // a citation clicked in Ask: the panel shows its passage with the quote highlighted
  const [highlight, setHighlight] = useState<Citation | null>(null);
  const openPaper = (r: number | null, citation?: Citation) => {
    setHighlight(citation ?? null);
    if (r) navigate(`/app/topics/${id}/papers/${r}${suffix}`);
    else if (citation?.uploaded) navigate(`/app/topics/${id}/uploads/${citation.paper_id}${suffix}`);  // not rated yet
  };
  const openUpload = (paperId: number) => {
    setHighlight(null);
    navigate(`/app/topics/${id}/uploads/${paperId}${suffix}`);
  };

  const selected = report?.papers.find((p) => p.rank === rank) ?? null;
  // rated uploads are IN the report (ranked like the others); these are ready but not rated (yet)
  const readyUploads = (uploads.data ?? []).filter((u) => u.status === "ready" && u.paper_id != null && u.rank == null);
  const selectedUpload = readyUploads.find((u) => u.paper_id === uploadId) ?? null;
  // Only when the paper (or the data) changes: setting the panel re-renders the layout, so running this
  // on every render would loop forever.
  useEffect(() => {
    const go = (path: string) => navigate(path);
    setPanel(report && selected
      ? <PaperPanel report={report} paper={selected} onClose={() => go(`/app/topics/${id}${suffix}`)}
                    onOpen={(r) => go(`/app/topics/${id}/papers/${r}${suffix}`)}
                    highlight={highlight && highlight.rank === selected.rank ? highlight : null} />
      : selectedUpload
        ? <UploadPanel topicId={id} upload={selectedUpload} onClose={() => go(`/app/topics/${id}${suffix}`)}
                       highlight={highlight && highlight.paper_id === selectedUpload.paper_id ? highlight : null} />
        : null);
  }, [report, selected, selectedUpload, id, suffix, navigate, setPanel, highlight]);
  useEffect(() => () => setPanel(null), [setPanel]); // leaving the page closes the panel

  return (
    <>
      <PageHeader title={report?.topic ?? (topic.error ? "Topic" : "Loading…")}
                  menu={[
                    { label: "Back to the Library", icon: Library, onSelect: () => navigate("/app") },
                    { label: "Close this tab", icon: X, onSelect: () => { close(id); navigate("/app"); } },
                  ]}
                  actions={report && <AnalyseButton topicId={id} analysed={!!report.gaps} />} />
      {topic.isPending && <SkeletonRows rows={8} columns={4} />}
      {topic.error && <TopicError error={topic.error} />}
      {report && (
        <>
          <div className="viewbar">
            {VIEWS.map((v) => (
              <button key={v} className={v === view ? "view-tab active" : "view-tab"}
                      onClick={() => setSearch(v === "papers" ? {} : { view: v })}>
                {v[0].toUpperCase() + v.slice(1)}
                {v === "papers" && <span className="count">{report.papers.length + readyUploads.length}</span>}
                {v === "connections" && !!report.connections?.length && <span className="count">{report.connections.length}</span>}
                {v === "uploads" && !!uploads.data?.length && <span className="count">{uploads.data.length}</span>}
              </button>
            ))}
          </div>
          <div className="main-body">
            {view === "papers" && <PaperTable papers={report.papers} selected={rank} onSelect={openPaper}
                                              uploads={readyUploads} selectedUpload={uploadId} onSelectUpload={openUpload} />}
            {view === "connections" && <ConnectionsView report={report} onOpen={openPaper} />}
            {view === "gaps" && <GapsView report={report} />}
            {view === "overview" && <OverviewView report={report} />}
            {view === "ask" && <AskView key={id} topicId={id} onOpen={openPaper} />}
            {view === "write" && <WriteView key={id} topicId={id} onOpen={openPaper} />}
            {view === "uploads" && <UploadsView key={id} topicId={id} />}
          </div>
        </>
      )}
    </>
  );
}

function TopicError({ error }: { error: Error }) {
  const notReady = error instanceof ApiError && error.status === 409;
  return (
    <div className="empty">
      <strong>{notReady ? "No results yet" : "Can't open this topic"}</strong>
      {notReady ? "This research is still running, or it failed (see Runs)." : error.message}
    </div>
  );
}

function AnalyseButton({ topicId, analysed }: { topicId: number; analysed: boolean }) {
  const analyse = useAnalyze(topicId);
  const jobs = useJobs();
  const running = (jobs.data ?? []).some((j) => j.kind === "analyze" && j.params.topic_id === topicId && isActive(j));
  if (running || analyse.isPending) {
    return <span className="muted nowrap"><Loader2 size={14} className="spin" /> Analysing…</span>;
  }
  return (
    <span className="nowrap">
      {analyse.error && <span className="error-inline">{analyse.error.message}</span>}
      <button className="small-button" onClick={() => analyse.mutate(analysed)}
              title={analysed ? "Analyse again (claims, quality, connections, gaps)" : "Find claims, quality, connections and gaps"}>
        {analysed ? "Re-analyse" : "Analyse"}
      </button>
    </span>
  );
}
