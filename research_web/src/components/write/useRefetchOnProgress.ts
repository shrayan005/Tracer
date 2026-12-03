import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { refetchDelay } from "../../lib/draft";

/** While a draft is written or revised, fetch it again on each new job progress event, so the sections saved so
 *  far appear at once. A burst of events costs at most one GET a second: the first schedules a fetch, the ones
 *  before it runs are covered by it (it fetches the newest state). */
export function useRefetchOnProgress(draftId: number, events: number, enabled: boolean) {
  const client = useQueryClient();
  const lastAt = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!enabled || events === 0 || timer.current) return;
    timer.current = setTimeout(() => {
      timer.current = null;
      lastAt.current = Date.now();
      void client.invalidateQueries({ queryKey: ["draft", draftId] });
    }, refetchDelay(lastAt.current, Date.now()));
  }, [events, enabled, draftId, client]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }, []);
}
