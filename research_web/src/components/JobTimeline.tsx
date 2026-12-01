import { useState } from "react";
import { useJobTimeline } from "../api/queries";
import type { JobInfo, JobTimeline as Timeline } from "../api/types";
import { isActive } from "../lib/status";
import { describe, formatMs, waterfall } from "../lib/timeline";

/** Where a finished job spent its time: a summary ("waiting on rate limits 22s"), then a waterfall where every
 *  bar is one piece of work at its real start and length. Saved when the job ends (app/common/tracing.py). */
export function JobTimeline({ job, open }: { job: JobInfo; open: boolean }) {
  const finished = !isActive(job);
  const timeline = useJobTimeline(job.id, open && finished);
  if (!finished) return <p className="muted small">The timeline appears when the job has finished.</p>;
  if (timeline.isPending) return <p className="muted small">Loading the timeline…</p>;
  if (timeline.error) return <p className="error">{timeline.error.message}</p>;
  if (!timeline.data.summary) return <p className="muted small">No timeline for this job (it ran before timelines were recorded).</p>;
  return <TimelineView timeline={timeline.data} />;
}

const SHARES: [keyof NonNullable<Timeline["summary"]>, string, string][] = [
  ["llm_ms", "AI providers", "k-attempt"],
  ["http_ms", "Searches", "k-http"],
  ["embed_ms", "Embeddings", "k-embed"],
  ["wait_ms", "Rate-limit waits", "k-wait"],
  ["queue_ms", "Slot waits", "k-queue"],
  ["other_ms", "Other (code, DB)", "k-other"],
];

const LEGEND: [string, string][] = [["k-stage", "step"], ["k-attempt", "AI call"], ["k-http", "search"],
  ["k-embed", "embedding"], ["k-wait", "rate-limit wait"], ["k-queue", "slot wait"]];

export function TimelineView({ timeline }: { timeline: Timeline }) {
  const [all, setAll] = useState(false);
  const summary = timeline.summary!;
  const total = Math.max(summary.total_ms, 1);
  const spans = timeline.spans ?? [];
  const rows = waterfall(spans, total, all ? { maxDepth: 6, minShare: 0 } : undefined);

  return (
    <div className="timeline">
      <p className="tl-head">
        Took <strong>{formatMs(summary.total_ms)}</strong> · {summary.llm_calls} AI requests
        ({summary.llm_attempts} provider calls{summary.failed_attempts ? `, ${summary.failed_attempts} failed` : ""})
      </p>

      <div className="tl-shares">
        {SHARES.filter(([key]) => (summary[key] as number) > 0).map(([key, label, kind]) => {
          const ms = summary[key] as number;
          return (
            <div className="tl-share" key={key}>
              <span className="tl-share-label">{label}</span>
              <span className="tl-share-track"><span className={`tl-share-fill ${kind}`} style={{ width: `${(ms / total) * 100}%` }} /></span>
              <span className="tl-share-num">{formatMs(ms)}</span>
            </div>
          );
        })}
        <p className="muted small">Things that ran at the same time are counted once, so a row is never longer than the job.</p>
      </div>

      {summary.waits.length > 0 && (
        <p className="tl-waits">
          <strong>Why it waited:</strong>{" "}
          {summary.waits.map((w) => `${w.label} ${w.count > 1 ? `×${w.count} ` : ""}(${formatMs(w.ms)})`).join(" · ")}
        </p>
      )}

      <div className="tl-chart" role="list" aria-label="Job timeline">
        {rows.map((r) => (
          <div className={`tl-row depth-${r.depth}`} role="listitem" key={r.span_id} title={describe(r)}>
            <span className="tl-name" style={{ paddingLeft: `${(r.depth - 1) * 12}px` }}>
              {r.name}{r.status === "error" && <span className="tl-failed"> ✗</span>}
            </span>
            <span className="tl-track">
              <span className={`tl-bar k-${r.kind}${r.status === "error" ? " failed" : ""}`}
                    style={{ left: `${r.left}%`, width: `${Math.min(r.width, 100 - r.left)}%` }} />
            </span>
            <span className="tl-num">{formatMs(r.duration_ms)}</span>
          </div>
        ))}
      </div>
      <div className="tl-foot">
        <span className="tl-legend">
          {LEGEND.map(([kind, label]) => <span key={kind}><i className={kind} /> {label}</span>)}
        </span>
        <button type="button" className="link-button" onClick={() => setAll((v) => !v)}>
          {all ? "Show the main parts" : `Show everything (${spans.length - 1})`}
        </button>
      </div>
    </div>
  );
}
