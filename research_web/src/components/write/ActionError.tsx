import { AlertTriangle } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { ApiError } from "../../api/client";
import { draftErrorText } from "../../lib/draft";

/** A failed draft request, in plain words. "Not prepared for questions" gets a way to the Ask tab, where
 *  preparing happens; a used-up budget is a warning, not an error. */
export function ActionError({ error }: { error: Error | null | undefined }) {
  const [, setSearch] = useSearchParams();
  if (!error) return null;
  const status = error instanceof ApiError ? error.status : undefined;
  const { text, prepare } = draftErrorText(status, error.message);
  return (
    <div className={status === 429 ? "notice" : "notice notice-error"} role="alert">
      <AlertTriangle size={16} />
      <span>{text}</span>
      {prepare && <button type="button" className="link-button notice-link" onClick={() => setSearch({ view: "ask" })}>Open the Ask tab</button>}
    </div>
  );
}
