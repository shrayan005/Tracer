import type { ReportPaper } from "../../api/types";
import type { CiteEdge, RelationEdge } from "../../lib/paperMap";
import { citeName, LINE_WORDS, LineSample } from "./shared";

const ORDER = { disagree: 0, mixed: 1, agree: 2 } as const;

/** Every line of the map as text: readable without the picture (screen readers, print, a phone). */
export function MapList({ relations, cites, byId, citesNote, onOpen }: {
  relations: RelationEdge[]; cites: CiteEdge[]; byId: Map<number, ReportPaper>; citesNote: string | null;
  onOpen: (rank: number) => void;
}) {
  const rank = (id: number) => byId.get(id)?.rank ?? 0;
  const name = (id: number) => (
    <button type="button" className="map-paper-link" onClick={() => onOpen(rank(id))}
            title={`Open: ${byId.get(id)?.paper.title ?? ""}`}>{citeName(byId, id)}</button>
  );
  const findings = [...relations].sort((x, y) => ORDER[x.relation] - ORDER[y.relation] || rank(x.a) - rank(y.a) || rank(x.b) - rank(y.b));
  const citations = [...cites].sort((x, y) => rank(x.citing) - rank(y.citing) || rank(x.cited) - rank(y.cited));

  return (
    <div className="map-listview">
      <section>
        <h3 className="map-list-title">Shared findings <span className="map-count">{findings.length}</span></h3>
        {findings.length ? (
          <ul className="map-rows">
            {findings.map((e) => (
              <li key={`r${e.a}-${e.b}`}>
                <span className={`map-kind kind-${e.relation}`}><LineSample kind={e.relation} width={18} />{LINE_WORDS[e.relation].name}</span>
                <div className="map-row-main">
                  <p>{name(e.a)} <span className="muted">and</span> {name(e.b)}</p>
                  <ul className="map-questions">
                    {e.questions.map((q) => (
                      <li key={q.question}>
                        {e.relation === "mixed" && <span className={q.same ? "map-same" : "map-differ"}>{q.same ? "Same answer" : "Different answers"} · </span>}
                        {q.question}
                      </li>
                    ))}
                  </ul>
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="map-none">No two papers here answer the same question.</p>}
      </section>

      <section>
        <h3 className="map-list-title">Citations <span className="map-count">{citations.length}</span></h3>
        {citesNote ? <p className="map-none">{citesNote}</p> : citations.length ? (
          <ul className="map-rows">
            {citations.map((e) => (
              <li key={`c${e.citing}-${e.cited}`}>
                <span className="map-kind kind-cite"><LineSample kind="cite" width={18} />Cites</span>
                <div className="map-row-main"><p>{name(e.citing)} <span className="muted">cites</span> {name(e.cited)}</p></div>
              </li>
            ))}
          </ul>
        ) : <p className="map-none">None of these papers cites another one here.</p>}
      </section>
    </div>
  );
}
