import { Loader2 } from "lucide-react";
import { useReadiness } from "../../api/queries";
import type { OpenPaper } from "../CitationChip";
import { Conversation } from "./Conversation";
import { Prepare } from "./Prepare";

export type { OpenPaper };

/** Ask this topic's papers. Answers come only from them; every sentence cites a passage whose quote was checked.
 *  Render it with key={topicId}: a new topic then starts with a fresh conversation (and stops a running answer). */
export function AskView({ topicId, onOpen }: { topicId: number; onOpen: OpenPaper }) {
  const readiness = useReadiness(topicId);
  if (readiness.isPending) return <div className="ask"><div className="thread"><div className="thread-inner"><Loader2 size={16} className="spin muted" /></div></div></div>;
  if (readiness.error) return <div className="empty"><strong>Can't ask here</strong>{readiness.error.message}</div>;
  if (!readiness.data.prepared) return <Prepare topicId={topicId} />;
  return <Conversation topicId={topicId} onOpen={onOpen} prepared={readiness.data.prepared} papers={readiness.data.papers} />;
}
