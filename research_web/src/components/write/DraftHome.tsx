import { AlertTriangle, ChevronRight, FileText, Loader2, Plus } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useDrafts } from "../../api/queries";
import type { DraftSummary } from "../../api/draftTypes";
import { DRAFT_TYPES, draftDate, draftTypeName, isBusy, LIST_STATUS, titleTag } from "../../lib/draft";
import { SkeletonRows } from "../Skeleton";
import { BackToDrafts } from "./BackToDrafts";
import { NewDraftForm } from "./NewDraftForm";

/** The topic's drafts (newest first) and the "New draft" form, which takes the list's place while open; with no
 *  drafts yet, a short intro and the form show at once. */
export function DraftHome({ topicId, onOpenDraft }: { topicId: number; onOpenDraft: (id: number) => void }) {
  const drafts = useDrafts(topicId);
  // a preset from elsewhere (a research idea: &new=research_proposal&focus=...) opens the form filled in
  const [search, setSearch] = useSearchParams();
  const presetType = DRAFT_TYPES.find((t) => t.value === search.get("new"))?.value ?? null;
  const presetFocus = search.get("focus") ?? undefined;
  const [adding, setAdding] = useState(!!presetType);
  const clearPreset = () => {
    if (!presetType) return;
    const next = new URLSearchParams(search);
    next.delete("new");
    next.delete("focus");
    setSearch(next, { replace: true });
  };
  const created = (id: number) => { setAdding(false); onOpenDraft(id); };   // (opening a draft drops the preset)
  const form = (onCancel?: () => void) => (
    <NewDraftForm key={`${presetType}-${presetFocus}`} topicId={topicId} onCreated={created} onCancel={onCancel}
                  initialType={presetType ?? undefined} initialFocus={presetFocus} />
  );
  if (drafts.isPending) return <SkeletonRows rows={3} columns={2} />;
  if (drafts.error) return <div className="empty"><strong>Can't load the drafts</strong>{drafts.error.message}</div>;
  const list = drafts.data;

  if (!list.length) {
    return (
      <>
        <header className="write-intro">
          <h2 className="write-title">Write a draft from these papers</h2>
          <p className="write-intro-lede">
            Choose what to write, check the outline, then get a draft where every sentence cites a passage from these
            papers, with its quotes and numbers checked against the text.
          </p>
        </header>
        {form()}
      </>
    );
  }
  if (adding) {
    return (
      <>
        <div className="write-top"><BackToDrafts onBack={() => { setAdding(false); clearPreset(); }} /></div>
        {form(() => { setAdding(false); clearPreset(); })}
      </>
    );
  }

  return (
    <section aria-labelledby="drafts-title">
      <div className="write-list-head">
        <div>
          <h2 id="drafts-title" className="write-title">Drafts <span className="write-count-badge">{list.length}</span></h2>
          <p className="write-lede">Cited drafts written from this topic's papers, newest first.</p>
        </div>
        <span className="spacer" />
        <button type="button" className="primary-button" onClick={() => setAdding(true)}><Plus size={15} /> New draft</button>
      </div>
      <ul className="plain draft-list">
        {list.map((d) => <li key={d.id}><DraftRow draft={d} onOpen={() => onOpenDraft(d.id)} /></li>)}
      </ul>
    </section>
  );
}

/** One draft: its title (a leading "[eval]" as a small tag), type, when it was made, and a status only when
 *  it isn't finished. The whole row opens it. */
function DraftRow({ draft: d, onOpen }: { draft: DraftSummary; onOpen: () => void }) {
  const title = d.title || `Untitled ${draftTypeName(d.type).toLowerCase()}`;
  const { tag, text } = titleTag(title);
  const date = draftDate(d.created_at);
  return (
    <button type="button" className="draft-row" onClick={onOpen}>
      <span className="draft-row-icon" aria-hidden><FileText size={16} /></span>
      <span className="draft-row-main">
        <span className="draft-row-title">
          {tag && <span className="draft-tag">{tag}</span>}
          {text}
        </span>
        <span className="draft-row-meta">
          {draftTypeName(d.type)}
          <span className="draft-row-date-inline"> · {date}</span>
        </span>
      </span>
      {d.status !== "done" && (
        <span className={`draft-status draft-status-${d.status}`}>
          {isBusy(d.status) ? <Loader2 size={12} className="spin" />
            : d.status === "failed" ? <AlertTriangle size={12} /> : <span className="draft-status-dot" aria-hidden />}
          {LIST_STATUS[d.status]}
        </span>
      )}
      <time className="draft-row-date" dateTime={d.created_at} title={new Date(d.created_at).toLocaleString()}>{date}</time>
      <ChevronRight size={16} className="draft-row-go" aria-hidden />
    </button>
  );
}
