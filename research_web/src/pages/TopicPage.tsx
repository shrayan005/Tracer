import { CircleDashed, FileUp, GitCompareArrows, LayoutList, Library, Lightbulb, Loader2, type LucideIcon, MessageSquareText, PenLine, Rows3, Waypoints, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useOutletContext, useParams, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { isActive, useAnalyze, useJobs, useTopic, useUploads } from "../api/queries";
import { PaperPanel } from "../components/PaperPanel";
import { PaperMap } from "../components/PaperMap";
import { PaperTable } from "../components/PaperTable";
import { AskView } from "../components/ask/AskView";
import { SkeletonRows } from "../components/Skeleton";
import type { Citation } from "../api/types";
import type { OpenPaper } from "../components/CitationChip";
import { CitationViewer, citationTarget, type PdfTarget } from "../components/pdf/CitationViewer";
import { ConnectionsView, GapsView, OverviewView } from "../components/ReportViews";
import { IdeasView } from "../components/IdeasView";
import { UploadPanel } from "../components/UploadPanel";
import { UploadsView } from "../components/UploadsView";
import { WriteView } from "../components/write/WriteView";
import type { LayoutContext } from "../layout/AppLayout";
import { PageHeader } from "../layout/PageHeader";
import { useOpenTopics } from "../lib/openTopics";

const VIEWS = ["papers", "connections", "map", "gaps", "overview", "ask", "ideas", "write", "uploads"] as const;
type View = (typeof VIEWS)[number];
/** The view bar, in groups: what the papers say, then working with them, then your own PDFs. */
const VIEW_GROUPS: { view: View; label: string; icon: LucideIcon; hint: string }[][] = [
  [
    { view: "papers", label: "Papers", icon: Rows3, hint: "The selected papers, ranked" },
    { view: "map", label: "Map", icon: Waypoints, hint: "How the papers relate: agree, disagree, cite" },
    { view: "connections", label: "Connections", icon: GitCompareArrows, hint: "Questions several papers answer, side by side" },
    { view: "gaps", label: "Gaps", icon: CircleDashed, hint: "What the evidence doesn't cover yet" },
    { view: "overview", label: "Overview", icon: LayoutList, hint: "How the papers were found and chosen" },
  ],
  [
    { view: "ask", label: "Ask", icon: MessageSquareText, hint: "Ask questions; answers cite the passages" },
    { view: "ideas", label: "Ideas", icon: Lightbulb, hint: "New studies these papers point to, with a guide on how to do each" },
    { view: "write", label: "Write", icon: PenLine, hint: "Write a cited draft from these papers" },
  ],
  [{ view: "uploads", label: "Your PDFs", icon: FileUp, hint: "Add your own PDFs to this topic" }],
];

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
  // "Paper details" from the PDF viewer: the paper panel shows the cited passage with the quote highlighted
  const [highlight, setHighlight] = useState<Citation | null>(null);
  // a citation clicked in Ask or a draft: the PDF viewer, with the passage highlighted, in the right-hand panel.
  // The page underneath stays where it was (no navigation); another citation swaps the viewer's content.
  const [viewing, setViewing] = useState<{ target: PdfTarget; trigger: HTMLElement | null } | null>(null);
  const [viewedTopic, setViewedTopic] = useState(id);
  if (viewedTopic !== id) {            // another topic (same page component): its citations aren't this one's
    setViewedTopic(id);
    setViewing(null);
  }
  const titleOf = (paperId: number) =>
    report?.papers.find((p) => p.paper_id === paperId)?.paper.title
    ?? (uploads.data ?? []).find((u) => u.paper_id === paperId)?.title ?? null;
  const openPaper: OpenPaper = (r, citation, trigger) => {
    if (citation) {
      setViewing({ target: citationTarget(citation, id, titleOf(citation.paper_id)), trigger: trigger ?? null });
      return;
    }
    setViewing(null);
    setHighlight(null);
    if (r) navigate(`/app/topics/${id}/papers/${r}${suffix}`);
  };
  // an idea's "Write as a proposal": the Write tab opens its new-draft form as a research proposal on that question
  const writeProposal = (focus: string) => {
    const next = new URLSearchParams(search);
    next.set("view", "write");
    next.delete("draft");
    next.set("new", "research_proposal");
    next.set("focus", focus.slice(0, 300));
    setSearch(next);
  };
  const openUpload = (paperId: number) => {
    setViewing(null);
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
    if (viewing) {
      const { target, trigger } = viewing;
      const citation = target.citation ?? null;
      const rank = citation?.rank ?? report?.papers.find((p) => p.paper_id === target.paperId)?.rank ?? null;
      // "Paper details": the paper (or your PDF) in the panel, with the cited passage marked in its text
      const details = () => {
        setViewing(null);
        setHighlight(citation);
        if (rank) go(`/app/topics/${id}/papers/${rank}${suffix}`);
        else go(`/app/topics/${id}/uploads/${target.paperId}${suffix}`);
      };
      // the SAME element type at the same place: another citation swaps the content, the panel stays open
      setPanel(<CitationViewer target={target} returnFocus={trigger} onClose={() => setViewing(null)}
                               onDetails={rank || citation?.uploaded ? details : undefined} />);
      return;
    }
    setPanel(report && selected
      ? <PaperPanel report={report} paper={selected} onClose={() => go(`/app/topics/${id}${suffix}`)}
                    onOpen={(r) => go(`/app/topics/${id}/papers/${r}${suffix}`)}
                    onViewPdf={(target, trigger) => setViewing({ target, trigger })}
                    highlight={highlight && highlight.rank === selected.rank ? highlight : null} />
      : selectedUpload
        ? <UploadPanel topicId={id} upload={selectedUpload} onClose={() => go(`/app/topics/${id}${suffix}`)}
                       highlight={highlight && highlight.paper_id === selectedUpload.paper_id ? highlight : null} />
        : null);
  }, [report, selected, selectedUpload, id, suffix, navigate, setPanel, highlight, viewing]);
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
          <nav className="viewbar" aria-label="Topic views">
            {VIEW_GROUPS.map((group, g) => (
              <div key={g} className="view-group">
                {group.map(({ view: v, label, icon: Icon, hint }) => {
                  const count = v === "papers" ? report.papers.length + readyUploads.length
                    : v === "connections" ? report.connections?.length
                    : v === "uploads" ? uploads.data?.length : undefined;
                  return (
                    <button key={v} className={v === view ? "view-tab active" : "view-tab"} title={hint}
                            aria-current={v === view ? "page" : undefined}
                            onClick={() => setSearch(v === "papers" ? {} : { view: v })}>
                      <Icon size={15} strokeWidth={1.8} aria-hidden="true" />
                      {label}
                      {!!count && <span className="count">{count}</span>}
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>
          <div className="main-body">
            {view === "papers" && <PaperTable papers={report.papers} selected={rank} onSelect={openPaper}
                                              uploads={readyUploads} selectedUpload={uploadId} onSelectUpload={openUpload} />}
            {view === "connections" && <ConnectionsView report={report} onOpen={openPaper} />}
            {view === "map" && <PaperMap report={report} onOpen={openPaper} />}
            {view === "gaps" && <GapsView report={report} />}
            {view === "overview" && <OverviewView report={report} />}
            {view === "ask" && <AskView key={id} topicId={id} onOpen={openPaper} />}
            {view === "ideas" && <IdeasView report={report} onOpen={openPaper} onWrite={writeProposal} />}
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
