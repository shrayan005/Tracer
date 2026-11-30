import { Loader2, Sparkle } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { isActive, useJobs, usePrepare } from "../../api/queries";
import { useNow } from "../../lib/useNow";

/** Not prepared yet. Preparing is part of the RESEARCH RUN (after its results are saved) and continues by itself
 *  when Gemini's limit or the run's time stops it, so this tab mostly just shows where it is. Only two cases ask
 *  anything of you: a topic researched before this existed (started once by itself), and giving up after all
 *  automatic tries (then "Try again"). */
export function Prepare({ topicId }: { topicId: number }) {
  const prepare = usePrepare(topicId);
  const jobs = useJobs();
  const mine = (jobs.data ?? []).filter((j) => j.topic_id === topicId || j.params.topic_id === topicId);
  const running = mine.find(isActive);
  const lastIndex = mine.filter((j) => j.kind === "index").sort((a, b) => b.id - a.id)[0];
  const gaveUp = !running && !prepare.isPending && (lastIndex?.status === "failed" || !!prepare.error);
  const noText = !running && !prepare.isPending && lastIndex?.status === "done";   // finished, nothing to search
  const started = useRef<number | null>(null);                 // the topic it was started for (once per topic)

  useEffect(() => {          // old topics only: nothing ran for this topic yet -> start once, by itself
    if (!jobs.isSuccess || running || lastIndex || started.current === topicId || prepare.isPending || prepare.error) return;
    started.current = topicId;
    prepare.mutate();
  }, [jobs.isSuccess, running, lastIndex, topicId, prepare]);

  const waitUntil = running?.kind === "index" && typeof running.params.not_before === "string"
    ? new Date(running.params.not_before) : null;
  const now = useNow(15_000);
  const waiting = waitUntil !== null && waitUntil.getTime() > now;

  return (
    <div className="empty empty-card">
      <Sparkle size={22} className="empty-icon" />
      <strong>{gaveUp ? "Couldn't prepare for questions" : noText ? "Nothing to ask yet" : "Preparing the papers for questions"}</strong>
      {gaveUp ? (
        <>
          <p>Tracer tried several times by itself. You can try again now.</p>
          <button className="primary-button" onClick={() => prepare.mutate()}>Try again</button>
          {(prepare.error?.message ?? lastIndex?.error) && <p className="error">{prepare.error?.message ?? lastIndex?.error}</p>}
        </>
      ) : noText ? (
        <p>None of this topic's papers has text that can be searched (no abstract or full text).</p>
      ) : (
        <>
          <p>This happens by itself as part of the research. You don't need to do anything.</p>
          <p className="muted inline-flex">
            <Loader2 size={14} className="spin" />
            {waitUntil && waiting ? `Gemini's free limit was reached: it continues by itself at ${waitUntil.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
              : running && running.kind !== "index" ? "Finishing the research, then preparing…"
              : "Preparing…"}
            {running && <Link className="link-button" to={`/app/new?job=${running.id}`}>follow the steps</Link>}
          </p>
        </>
      )}
    </div>
  );
}
