import { ChevronRight, FileText, Loader2, Plus } from "lucide-react";
import { useState } from "react";
import { useDrafts } from "../../api/queries";
import { draftTypeName, isBusy, STATUS_TEXT } from "../../lib/draft";
import { relativeDate } from "../../lib/format";
import { SkeletonRows } from "../Skeleton";
import { NewDraftForm } from "./NewDraftForm";

/** The topic's drafts (newest first) and the "New draft" form; with no drafts yet, the form shows at once. */
export function DraftHome({ topicId, onOpenDraft }: { topicId: number; onOpenDraft: (id: number) => void }) {
  const drafts = useDrafts(topicId);
  const [adding, setAdding] = useState(false);
  if (drafts.isPending) return <SkeletonRows rows={3} columns={2} />;
  if (drafts.error) return <div className="empty"><strong>Can't load the drafts</strong>{drafts.error.message}</div>;
  const list = drafts.data;
  const showForm = adding || !list.length;

  return (
    <>
      {!list.length && (
        <div className="intro">
          <h2 className="intro-title">Write a draft from these papers</h2>
          <ol className="plain write-howto">
            <li><span className="source-n">1</span><span><strong>Choose</strong> what to write and for whom.</span></li>
            <li><span className="source-n">2</span><span><strong>Check the outline</strong> Tracer plans, and change anything.</span></li>
            <li><span className="source-n">3</span><span><strong>Get a draft</strong> where every sentence cites a passage from
              these papers, with its quotes and numbers checked by code.</span></li>
          </ol>
        </div>
      )}
      {!!list.length && (
        <section aria-labelledby="drafts-title">
          <div className="write-head">
            <h2 id="drafts-title" className="write-h2">Drafts</h2>
            <span className="spacer" />
            {!adding && <button type="button" className="btn-outline" onClick={() => setAdding(true)}><Plus size={14} /> New draft</button>}
          </div>
          <ul className="plain upload-list">
            {list.map((d) => (
              <li key={d.id}>
                <button type="button" className="draft-row" onClick={() => onOpenDraft(d.id)}>
                  <FileText size={16} className="draft-row-icon" />
                  <span className="upload-main">
                    <span className="upload-title">{d.title || `Untitled ${draftTypeName(d.type).toLowerCase()}`}</span>
                    <span className="upload-meta">
                      {draftTypeName(d.type)} · {relativeDate(d.created_at)}
                    </span>
                  </span>
                  <span className={d.status === "failed" ? "pill pill-warn" : d.status === "done" ? "pill pill-brand" : "pill"}>
                    {isBusy(d.status) && <Loader2 size={11} className="spin" />} {STATUS_TEXT[d.status]}
                  </span>
                  <ChevronRight size={16} className="muted" />
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {showForm && (
        <NewDraftForm topicId={topicId} onCreated={(id) => { setAdding(false); onOpenDraft(id); }}
                      onCancel={list.length ? () => setAdding(false) : undefined} />
      )}
    </>
  );
}
