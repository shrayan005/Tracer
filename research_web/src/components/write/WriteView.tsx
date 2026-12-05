import { AlertTriangle, Loader2, RotateCw } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { useDraft, useRebuildOutline, useWriteDraft } from "../../api/queries";
import type { DraftInfo } from "../../api/draftTypes";
import { draftTypeName, isBusy, stepOf } from "../../lib/draft";
import type { OpenPaper } from "../CitationChip";
import { SkeletonList } from "../Skeleton";
import { DraftDocument } from "./DraftDocument";
import { DraftHome } from "./DraftHome";
import { DraftProgress } from "./DraftProgress";
import { LiveSections } from "./DraftSections";
import { ActionError } from "./ActionError";
import { BackToDrafts } from "./BackToDrafts";
import { DeleteDraftButton } from "./DeleteDraftButton";
import { OutlineEditor } from "./OutlineEditor";
import { WriteSteps } from "./WriteSteps";
import "../../styles/write.css";

type Props = { topicId: number; onOpen: OpenPaper };

/** The Write tab: a topic's drafts, a new one, and the open draft (`&draft=<id>` in the URL), which moves
 *  through outlining -> outline you can edit -> writing (sections appear as they are checked) -> the checked
 *  draft, whose sections can be revised one at a time. */
export function WriteView({ topicId, onOpen }: Props) {
  const [search, setSearch] = useSearchParams();
  const draftId = search.get("draft") ? Number(search.get("draft")) : null;
  const openDraft = (id: number | null) => {
    const next = new URLSearchParams(search);
    next.delete("new");                               // a new-draft preset (DraftHome) is used up once a draft opens
    next.delete("focus");
    if (id) next.set("draft", String(id)); else next.delete("draft");
    setSearch(next);
  };
  return (
    <div className="column write">
      {draftId === null
        ? <DraftHome topicId={topicId} onOpenDraft={openDraft} />
        : <DraftPage id={draftId} topicId={topicId} onOpen={onOpen} onBack={() => openDraft(null)} />}
    </div>
  );
}

function DraftPage({ id, topicId, onOpen, onBack }: { id: number; topicId: number; onOpen: OpenPaper; onBack: () => void }) {
  const draft = useDraft(id);
  const back = <BackToDrafts onBack={onBack} />;
  if (draft.isPending) return <>{back}<SkeletonList rows={6} /></>;
  if (draft.error || draft.data.topic_id !== topicId) {
    return <>{back}<div className="empty"><strong>Can't open this draft</strong>{draft.error?.message ?? "It belongs to another topic."}</div></>;
  }
  const d = draft.data;
  // the finished draft (also while one of its sections is revised) has its own slim toolbar
  if (d.status === "done" || d.status === "revising") {
    return <DraftDocument draft={d} onOpen={onOpen} onDeleted={onBack} nav={back} />;
  }
  return (
    <>
      <div className="write-top">
        {back}
        <span className="spacer" />
        <span className="write-top-kind">{draftTypeName(d.brief.type ?? "literature_review")}</span>
      </div>
      <WriteSteps current={stepOf(d)} failed={d.status === "failed"} />
      {isBusy(d.status) && <DraftProgress draft={d} />}
      {d.status === "writing" && <LiveSections draft={d} onOpen={onOpen} />}
      {d.status === "outline_ready" && <OutlineEditor draft={d} onDeleted={onBack} />}
      {d.status === "failed" && <DraftFailed draft={d} onDeleted={onBack} />}
    </>
  );
}

/** Something went wrong: say which step, what, and offer the step to retry (a new outline, or writing again from
 *  the outline). */
function DraftFailed({ draft, onDeleted }: { draft: DraftInfo; onDeleted: () => void }) {
  const rebuild = useRebuildOutline(draft.id);
  const write = useWriteDraft(draft.id);
  const busy = rebuild.isPending || write.isPending;
  return (
    <section className="write-card write-failed" role="alert">
      <div className="write-failed-head">
        <span className="write-failed-icon"><AlertTriangle size={16} /></span>
        <div>
          <h2 className="write-h2">{draft.outline ? "Writing the draft failed" : "Planning the outline failed"}</h2>
          <p className="write-failed-error">{draft.error ?? "Something went wrong."}</p>
          <p className="write-lede">Nothing was lost{draft.outline ? ": your outline is kept" : ""}. Try again below.</p>
        </div>
      </div>
      <div className="write-actions">
        {draft.outline && (
          <button type="button" className="primary-button" disabled={busy} onClick={() => write.mutate()}>
            {write.isPending ? <Loader2 size={14} className="spin" /> : null} Write again from the outline
          </button>
        )}
        <button type="button" className={draft.outline ? "btn-outline" : "primary-button"} disabled={busy} onClick={() => rebuild.mutate()}>
          <RotateCw size={14} /> Plan a new outline
        </button>
        <span className="spacer" />
        <DeleteDraftButton draft={draft} onDeleted={onDeleted} />
      </div>
      <ActionError error={write.error ?? rebuild.error} />
    </section>
  );
}
