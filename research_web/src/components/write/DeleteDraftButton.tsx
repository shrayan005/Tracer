import { Trash2 } from "lucide-react";
import { useDeleteDraft } from "../../api/queries";
import type { DraftInfo } from "../../api/draftTypes";
import { useToast } from "../Toast";

/** Delete a draft after a confirm (it can't be undone), then `onDeleted` (back to the list). As a hook, so a
 *  "More" menu item can use it too. */
export function useConfirmDelete(draft: DraftInfo, onDeleted: () => void) {
  const remove = useDeleteDraft(draft.topic_id);
  const toast = useToast();
  const run = () => {
    if (!window.confirm(`Delete “${draft.title ?? "this draft"}”? This can't be undone.`)) return;
    remove.mutate(draft.id, { onSuccess: () => { toast("Draft deleted"); onDeleted(); } });
  };
  return { run, pending: remove.isPending, error: remove.error };
}

export function DeleteDraftButton({ draft, onDeleted }: { draft: DraftInfo; onDeleted: () => void }) {
  const remove = useConfirmDelete(draft, onDeleted);
  return (
    <>
      <button type="button" className="btn-outline btn-danger" disabled={remove.pending} onClick={remove.run}>
        <Trash2 size={14} /> Delete
      </button>
      {remove.error && <span className="error-inline">{remove.error.message}</span>}
    </>
  );
}
