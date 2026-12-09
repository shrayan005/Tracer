import {
  AlertTriangle, BookOpen, ChevronRight, ClipboardCheck, Download, FlaskConical, Lightbulb, Loader2, PenLine, RotateCw,
  Ruler, Users,
} from "lucide-react";
import { isActive, useJobs, useSuggestIdeas } from "../api/queries";
import type { EvidenceItem, ResearchIdea, ResearchReport } from "../api/types";
import { bareCitation } from "../lib/format";
import { Label, ViewHeader } from "./ReportViews";
import "../styles/ideas.css";

type Props = { report: ResearchReport; onOpen: (rank: number) => void; onWrite: (focus: string) => void };

const KIND: Record<ResearchIdea["kind"], string> = {
  replicate: "Repeat a result", resolve_disagreement: "Settle a disagreement", new_population: "New population",
  longer_study: "Longer study", better_method: "Better method", pool_evidence: "Pool the evidence",
  new_question: "New question",
};

const EVIDENCE: Record<EvidenceItem["kind"], string> = {
  gap: "Gap", limitation: "Limitation", disagreement: "Disagreement", agreement: "Papers agree",
  single_study: "One study only", future_work: "Authors suggest",
};

/** Research ideas: new studies the topic's papers point to. Each idea cites numbered evidence code found (gaps,
 *  disagreements, results only one paper reports, the authors' own future-work sentences); its "How to do it"
 *  guide is built by code from design templates and the papers' counted facts. One model call, on request. */
export function IdeasView({ report, onOpen, onWrite }: Props) {
  const suggest = useSuggestIdeas(report.topic_id);
  const jobs = useJobs();
  const job = (jobs.data ?? []).find((j) => j.kind === "ideas" && j.params.topic_id === report.topic_id && isActive(j));
  const busy = !!job || suggest.isPending;
  const ideas = report.ideas;
  const analysed = !!report.gaps || (report.connections ?? []).length > 0;

  if (!analysed) {
    return <div className="empty"><strong>Not analysed yet</strong>Run “Analyse” first: ideas build on the gaps and connections it finds.</div>;
  }
  const step = job?.progress?.length ? job.progress[job.progress.length - 1].message : "starting…";
  const action = busy
    ? <span className="muted nowrap"><Loader2 size={14} className="spin" /> {step}</span>
    : ideas
      ? <span className="ideas-actions">
          <a className="btn-outline" href={`/api/topics/${report.topic_id}/ideas.md`} download title="Download as Markdown"><Download size={14} /> Markdown</a>
          <button className="btn-outline" onClick={() => suggest.mutate(true)} title="Ask for new ideas (1 model call)"><RotateCw size={14} /> Suggest again</button>
        </span>
      : null;

  if (!ideas) {
    return (
      <div className="doc">
        <ViewHeader title="What could be studied next" actions={action} />
        <section className="doc-card ideas-start">
          <span className="icon-sq brand"><Lightbulb size={16} /></span>
          <div>
            <p>Get new studies these {report.papers.length} papers point to, each with a guide on how to do it.</p>
            <ul className="ideas-how">
              <li>Code first collects the evidence: gaps, where papers disagree, results only one paper reports, and what the authors say future research should do.</li>
              <li>One model call proposes studies; each must name the evidence it builds on, and code checks it.</li>
              <li>The guide (design steps, typical sample, what to report, sample size) is built from the papers' own facts, and similar published work is searched for.</li>
            </ul>
            {suggest.error && <p className="error-inline">{suggest.error.message}</p>}
            {busy ? action : <button className="primary-button" onClick={() => suggest.mutate(false)}><Lightbulb size={14} /> Suggest research ideas</button>}
          </div>
        </section>
      </div>
    );
  }

  const list = ideas.ideas ?? [];
  const evidenceList = ideas.evidence ?? [];
  const flags = ideas.flags ?? [];
  const evidence = new Map(evidenceList.map((e) => [e.id, e]));
  const ranks = new Map(report.papers.map((p) => [p.paper_id, p.rank]));
  const labels = new Map(report.papers.map((p) => [p.paper_id, p.in_text]));
  return (
    <div className="doc">
      <ViewHeader title="What could be studied next" actions={action}
                  sub={`${list.length} studies from ${evidenceList.length} pieces of evidence in ${report.papers.length} papers. Each names the evidence it builds on; the guide comes from the papers' own facts.`} />
      {suggest.error && <div className="notice notice-error"><AlertTriangle size={15} /><span>{suggest.error.message}</span></div>}
      {list.length === 0 && <div className="empty"><strong>No ideas passed the checks</strong>Try “Suggest again”.</div>}
      {list.map((idea, i) => (
        <IdeaCard key={i} n={i + 1} idea={idea} evidence={evidence} ranks={ranks} labels={labels} onOpen={onOpen} onWrite={onWrite} />
      ))}
      <details className="doc-card ideas-evidence">
        <summary><ChevronRight size={14} className="ideas-caret" /> All evidence the ideas could use ({evidenceList.length})</summary>
        <ul className="ideas-ev-list">
          {evidenceList.map((e) => <EvidenceRow key={e.id} e={e} />)}
        </ul>
      </details>
      {((ideas.dropped ?? 0) > 0 || flags.length > 0) && (
        <details className="ideas-flags muted small">
          <summary>What the checks changed{ideas.dropped ? ` (${ideas.dropped} idea${ideas.dropped > 1 ? "s" : ""} removed)` : ""}</summary>
          <ul>{flags.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

function EvidenceRow({ e }: { e: EvidenceItem }) {
  return (
    <li>
      <span className={`ev-id ev-${e.kind}`}>{e.id}</span>
      <span><span className="ev-kind">{EVIDENCE[e.kind]}</span> {e.text}</span>
    </li>
  );
}

type CardProps = {
  n: number; idea: ResearchIdea; evidence: Map<string, EvidenceItem>; ranks: Map<number, number>;
  labels: Map<number, string>; onOpen: (rank: number) => void; onWrite: (focus: string) => void;
};

function IdeaCard({ n, idea, evidence, ranks, labels, onOpen, onWrite }: CardProps) {
  const g = idea.guide;
  const size = g.sample_size;
  const similar = idea.similar ?? [];
  const [steps, fromPapers, measures, checklist, reading] =
    [g.steps ?? [], g.from_papers ?? [], g.outcomes_measured ?? [], g.report_checklist ?? [], g.reading ?? []];
  return (
    <article className="doc-card idea-card">
      <div className="idea-top">
        <span className="idea-n">{n}</span>
        <div className="idea-tags">
          <span className="tag">{KIND[idea.kind]}</span>
          <span className="tag">{g.design_label}</span>
        </div>
      </div>
      <h3 className="idea-title">{idea.title}</h3>
      <p className="idea-q">{idea.question}</p>

      <dl className="idea-pico">
        <div><dt>Who</dt><dd>{idea.population}</dd></div>
        <div><dt>Change</dt><dd>{idea.intervention}</dd></div>
        <div><dt>Compare with</dt><dd>{idea.comparison}</dd></div>
        <div><dt>Measure</dt><dd>{idea.outcomes.join(" · ")}</dd></div>
      </dl>

      <div>
        <Label>Why this study</Label>
        <p className="idea-why">{idea.why}</p>
        <ul className="ideas-ev-list">
          {idea.based_on.map((id) => evidence.get(id)).filter((e): e is EvidenceItem => !!e).map((e) => <EvidenceRow key={e.id} e={e} />)}
        </ul>
      </div>

      {(idea.flags ?? []).filter((f) => !f.startsWith("similar-work")).map((f, i) => (
        <div key={i} className="notice notice-warn"><AlertTriangle size={15} /><span>{f}</span></div>
      ))}
      {idea.possibly_done && (
        <div className="notice notice-warn"><AlertTriangle size={15} />
          <span>Close published work found: read it first. Your study may still add something (another population, a longer follow-up).</span>
        </div>
      )}
      {similar.length > 0 && (
        <div>
          <Label aside="found by search, closest first">Similar published work</Label>
          <ul className="idea-similar">
            {similar.map((w, i) => (
              <li key={i}>
                {w.url ? <a href={w.url} target="_blank" rel="noreferrer">{w.title}</a> : w.title}
                <span className="muted"> · {w.year ?? "n.d."}{w.in_topic ? " · already in this topic" : ""}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!idea.novelty_checked && <p className="muted small">Similar published work wasn't searched (the search failed or is off).</p>}

      <details className="idea-guide">
        <summary><ChevronRight size={14} className="ideas-caret" /> How to do it{g.reporting_guideline ? ` · report with ${g.reporting_guideline}` : ""}</summary>
        <ol className="idea-steps">
          {steps.map((s, i) => <li key={i}><strong>{s.title}.</strong> {s.detail}</li>)}
        </ol>
        {fromPapers.length > 0 && (
          <GuideBlock icon={<Users size={14} />} title="What the linked papers did">
            <ul>{fromPapers.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </GuideBlock>
        )}
        {measures.length > 0 && (
          <GuideBlock icon={<Ruler size={14} />} title="Measures they used (reuse them so results compare)">
            <ul>{measures.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </GuideBlock>
        )}
        {size && (
          <GuideBlock icon={<FlaskConical size={14} />} title={size.per_group ? `Sample size: ${size.total} participants` : "Sample size"}>
            <p>{size.note}</p>
          </GuideBlock>
        )}
        {checklist.length > 0 && (
          <GuideBlock icon={<ClipboardCheck size={14} />} title="Report what most studies here did not">
            <ul>{checklist.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </GuideBlock>
        )}
        {reading.length > 0 && (
          <GuideBlock icon={<BookOpen size={14} />} title="Read first">
            <div className="paper-tags">
              {reading.map((pid) => ranks.has(pid) && (
                <button key={pid} className="tag tag-button" onClick={() => onOpen(ranks.get(pid)!)}>{bareCitation(labels.get(pid) ?? "")}</button>
              ))}
            </div>
          </GuideBlock>
        )}
      </details>

      <div className="idea-foot">
        <button className="btn-outline" onClick={() => onWrite(idea.question)} title="Open the Write tab with a research proposal on this question">
          <PenLine size={14} /> Write as a proposal
        </button>
      </div>
    </article>
  );
}

function GuideBlock({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <section className="guide-block">
      <h4><span className="icon-sq">{icon}</span>{title}</h4>
      {children}
    </section>
  );
}
