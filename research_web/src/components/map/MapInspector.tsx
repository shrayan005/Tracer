import { ArrowLeft, ArrowRight } from "lucide-react";
import type { ReportPaper } from "../../api/types";
import { bareCitation, studyName } from "../../lib/format";
import { studyGroup, type CiteEdge, type Relation, type RelationEdge, type StudyGroup } from "../../lib/paperMap";
import { TrustDots } from "../TrustDots";
import { citeName, GROUP_NAMES, LINE_WORDS, LineSample, RELATION_VERB, type LineKind } from "./shared";

export type Filters = Record<LineKind, boolean>;
type CiteState = { loading: boolean; available: boolean };

/** The side panel when no paper is selected: what dots and lines mean, and which lines to show. */
export function MapKey({ papers, relations, cites, citeState, filters, onToggle }: {
  papers: ReportPaper[]; relations: RelationEdge[]; cites: CiteEdge[]; citeState: CiteState;
  filters: Filters; onToggle: (kind: LineKind, on: boolean) => void;
}) {
  const groups = (["review", "trial", "other"] as StudyGroup[])
    .map((g) => ({ g, n: papers.filter((p) => studyGroup(p.study_type) === g).length }));
  const count = (k: LineKind) => (k === "cite" ? cites.length : relations.filter((e) => e.relation === k).length);
  return (
    <div className="map-key">
      <section>
        <h3 className="map-eyebrow">Dots</h3>
        <ul className="map-groups">
          {groups.map(({ g, n }) => (
            <li key={g} className={n ? "" : "none"}><i className={`key-dot dot-${g}`} />{GROUP_NAMES[g]}<span className="map-count">{n}</span></li>
          ))}
        </ul>
        <p className="map-note">Colour is the kind of study. A bigger dot matched your topic better; the number is
          its rank in Papers.</p>
      </section>

      <section>
        <h3 className="map-eyebrow">Lines</h3>
        <ul className="map-filters">
          {(["agree", "disagree", "mixed", "cite"] as LineKind[]).map((k) => {
            const n = count(k);
            const unavailable = k === "cite" && !citeState.loading && !citeState.available;
            const disabled = !n || unavailable;
            return (
              <li key={k}>
                <label className={disabled ? "disabled" : ""}>
                  <input type="checkbox" checked={filters[k] && !disabled} disabled={disabled}
                         onChange={(e) => onToggle(k, e.target.checked)} />
                  <LineSample kind={k} />
                  <span className="map-filter-text">
                    <span className="map-filter-name">{LINE_WORDS[k].name}</span>
                    <span className="map-filter-hint">
                      {unavailable ? "Couldn't be read from OpenAlex right now" : LINE_WORDS[k].hint}
                    </span>
                  </span>
                  <span className="map-count">{k === "cite" && citeState.loading ? "…" : n}</span>
                </label>
              </li>
            );
          })}
        </ul>
      </section>

      <p className="map-hint">Select a dot to see its links. Double-click opens the paper.</p>
    </div>
  );
}

type Finding = { kind: Relation; other: number; questions: RelationEdge["questions"] };
type CiteLink = { kind: "cites" | "cited-by"; other: number };

// the links that say most come first: disagreements, then partial ones, then agreements
const ORDER: Record<Finding["kind"] | CiteLink["kind"], number> = { disagree: 0, mixed: 1, agree: 2, cites: 3, "cited-by": 4 };

/** The side panel for one paper: who it is, then its links in words, each a way to the paper at the other end. */
export function MapPaper({ paper, byId, relations, cites, citesShown, onSelect, onShowCites, onOpen, onClose }: {
  paper: ReportPaper; byId: Map<number, ReportPaper>; relations: RelationEdge[]; cites: CiteEdge[]; citesShown: boolean;
  onSelect: (id: number) => void; onShowCites: () => void; onOpen: (rank: number) => void; onClose: () => void;
}) {
  const id = paper.paper_id;
  const rank = (other: number) => byId.get(other)?.rank ?? 0;
  const findings: Finding[] = relations.filter((e) => e.a === id || e.b === id)
    .map((e) => ({ kind: e.relation, other: e.a === id ? e.b : e.a, questions: e.questions }));
  const citations: CiteLink[] = cites.filter((e) => e.citing === id || e.cited === id)
    .map((e) => ({ kind: e.citing === id ? "cites" : "cited-by", other: e.citing === id ? e.cited : e.citing }));
  const sort = <L extends Finding | CiteLink>(l: L[]) =>
    [...l].sort((x, y) => ORDER[x.kind] - ORDER[y.kind] || rank(x.other) - rank(y.other));
  const group = studyGroup(paper.study_type);

  const name = (other: number) => (
    <button type="button" className="map-paper-link" onClick={() => onSelect(other)}
            title={byId.get(other)?.paper.title}>{citeName(byId, other)}</button>
  );

  return (
    <div className="map-paper">
      <button type="button" className="map-back" onClick={onClose}><ArrowLeft size={14} /> All papers</button>

      <div className="map-paper-head">
        <p className="map-paper-cite">
          <span className={`rank-dot dot-${group}`}>{paper.rank}</span>
          {bareCitation(paper.in_text)}
        </p>
        <h3 className="map-paper-title">{paper.paper.title}</h3>
        <dl className="map-facts">
          <div><dt>Study</dt><dd>{studyName(paper.study_type)}</dd></div>
          <div><dt>Trust</dt><dd><TrustDots paper={paper} /></dd></div>
          {paper.paper.venue && <div><dt>Journal</dt><dd>{paper.paper.venue}</dd></div>}
        </dl>
        <button type="button" className="map-open" onClick={() => onOpen(paper.rank)}>
          Open paper <ArrowRight size={14} />
        </button>
      </div>

      <section>
        <h4 className="map-eyebrow">Shared findings <span className="map-count">{findings.length}</span></h4>
        {findings.length ? (
          <ul className="map-links">
            {sort(findings).map((l) => (
              <li key={`r${l.other}`}>
                <LineSample kind={l.kind} width={20} />
                <div>
                  <p>{RELATION_VERB[l.kind]} {name(l.other)} on:</p>
                  <ul className="map-questions">
                    {l.questions.map((q) => (
                      <li key={q.question}>
                        {l.kind === "mixed" && <span className={q.same ? "map-same" : "map-differ"}>{q.same ? "Same answer" : "Different answers"} · </span>}
                        {q.question}
                      </li>
                    ))}
                  </ul>
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="map-none">It doesn't answer a question that another paper here also answers.</p>}
      </section>

      <section>
        <h4 className="map-eyebrow">Citations <span className="map-count">{citations.length}</span></h4>
        {citations.length ? (
          <>
            {!citesShown && (
              <p className="map-none">Hidden on the map. <button type="button" className="map-inline-button" onClick={onShowCites}>Show citations</button></p>
            )}
            <ul className="map-links">
              {sort(citations).map((l) => (
                <li key={`${l.kind}${l.other}`}>
                  <LineSample kind="cite" width={20} />
                  <p>{l.kind === "cites" ? "Cites" : "Cited by"} {name(l.other)}</p>
                </li>
              ))}
            </ul>
          </>
        ) : <p className="map-none">It doesn't cite, and isn't cited by, another paper here.</p>}
      </section>
    </div>
  );
}
