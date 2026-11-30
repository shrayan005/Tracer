import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { asSentence, errorKind } from "../lib/errors";

/** An API error, shown the same way everywhere. A limit (429/503: wait and try again) is a calm notice with
 *  `limitHint`; a conflict (409) can carry `conflictAction` (e.g. a link to the run already going); anything
 *  else is an error, prefixed with `failed` ("Couldn't answer"). `inline`: one line under a box, not a card. */
export function ErrorNotice({ error, failed, limitHint, conflictAction, inline = false }: {
  error: Error; failed?: string; limitHint?: ReactNode; conflictAction?: ReactNode; inline?: boolean;
}) {
  const kind = errorKind(error);
  const text = asSentence(kind === "other" && failed ? `${failed}: ${error.message}` : error.message);
  const extra = (
    <>
      {kind === "limit" && limitHint && <span className="muted"> {limitHint}</span>}
      {kind === "conflict" && conflictAction && <> {conflictAction}</>}
    </>
  );
  if (inline) return <p className="error dock-error" role="alert">{text}{extra}</p>;
  return (
    <div className={kind === "limit" ? "notice" : "notice notice-error"} role="alert">
      <AlertTriangle size={16} />
      <span>{text}{extra}</span>
    </div>
  );
}
