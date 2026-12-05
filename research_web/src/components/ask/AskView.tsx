import { Loader2 } from "lucide-react";
import { useReadiness } from "../../api/queries";
import "../../styles/ask.css";
import type { OpenPaper } from "../CitationChip";
import { ErrorNotice } from "../ErrorNotice";
import { Conversation } from "./Conversation";
import { Prepare } from "./Prepare";

export type { OpenPaper };

/** Ask this topic's papers. Answers come only from them; every sentence cites a passage whose quote was checked.
 *  Render it with key={topicId}: a new topic then starts with a fresh conversation (and stops a running answer). */
export function AskView({ topicId, onOpen }: { topicId: number; onOpen: OpenPaper }) {
  const readiness = useReadiness(topicId);
  if (readiness.isPending) {
    return (
      <div className="ask">
        <p className="ask-loading" role="status"><Loader2 size={15} className="spin" /> Loading this topic's papers…</p>
      </div>
    );
  }
  if (readiness.error) {
    return (
      <div className="ask">
        <div className="ask-page">
          <ErrorNotice error={readiness.error} failed="Couldn't open Ask for this topic" />
          <button className="small-button" onClick={() => readiness.refetch()}>Try again</button>
        </div>
      </div>
    );
  }
  if (!readiness.data.prepared) return <Prepare topicId={topicId} papers={readiness.data.papers} />;
  return <Conversation topicId={topicId} onOpen={onOpen} prepared={readiness.data.prepared} papers={readiness.data.papers} />;
}
