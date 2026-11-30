import { useMemo } from "react";
import { useTopic } from "../../api/queries";
import { bareCitation } from "../../lib/format";

/** paper_id -> "Brose et al., 2003" for the topic's papers (from the topic report, already in the cache). */
export function usePaperLabels(topicId: number): Map<number, string> {
  const papers = useTopic(topicId).data?.papers;
  return useMemo(() => new Map((papers ?? []).map((p) => [p.paper_id, bareCitation(p.in_text)])), [papers]);
}

export const paperLabel = (labels: Map<number, string>, id: number) => labels.get(id) ?? `Paper #${id}`;
