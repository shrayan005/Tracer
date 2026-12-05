import { useEffect, useMemo, useState } from "react";
import { useCitations } from "../api/queries";
import type { ResearchReport } from "../api/types";
import { citeEdges, relationEdges } from "../lib/paperMap";
import { MapCanvas } from "./map/MapCanvas";
import { MapKey, MapPaper, type Filters } from "./map/MapInspector";
import { MapList } from "./map/MapList";
import type { LineKind } from "./map/shared";
import "../styles/map.css";

// More citation arrows than this (with a few findings to show instead) start switched off: even drawn quietly
// they bury the agree / disagree lines. One click in the side panel brings them back.
const QUIET_CITES = 30;

/** The topic's papers as dots (size = selection score, colour = kind of study) and the lines between them:
 *  agree / disagree / mixed from the checked connections, arrows for "cites". Selecting a dot shows its links
 *  in the side panel, which opens the paper; Map | List switches to the same lines as text. */
export function PaperMap({ report, onOpen }: { report: ResearchReport; onOpen: (rank: number) => void }) {
  const citations = useCitations(report.topic_id);
  const [mode, setMode] = useState<"map" | "list">("map");
  const [findings, setFindings] = useState({ agree: true, disagree: true, mixed: true });
  const [citesOn, setCitesOn] = useState<boolean | null>(null);       // null: decided by how many there are
  const [selected, setSelected] = useState<number | null>(null);

  const papers = report.papers;
  const byId = useMemo(() => new Map(papers.map((p) => [p.paper_id, p])), [papers]);
  const relations = useMemo(() => relationEdges(report.connections ?? []).filter((e) => byId.has(e.a) && byId.has(e.b)),
                            [report.connections, byId]);
  const cites = useMemo(() => citeEdges(citations.data?.links ?? [], new Set(byId.keys())), [citations.data, byId]);

  const citesShown = citesOn ?? (cites.length <= QUIET_CITES || relations.length < 3);
  const filters: Filters = { ...findings, cite: citesShown };
  const shownRelations = useMemo(() => relations.filter((e) => findings[e.relation]), [relations, findings]);
  const shownCites = citesShown ? cites : [];
  // dots are placed by every finding (switching one kind off never moves a dot) and by the citations when shown
  const placeBy = useMemo(() => [
    ...relations.map((e) => [e.a, e.b] as [number, number]),
    ...(citesShown ? cites.map((e) => [e.citing, e.cited] as [number, number]) : []),
  ], [relations, cites, citesShown]);

  // Esc clears the selection, wherever the focus is (a link in the side panel that was clicked is gone by then)
  useEffect(() => {
    if (selected === null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) setSelected(null); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [selected]);

  const toggle = (kind: LineKind, on: boolean) => {
    if (kind === "cite") setCitesOn(on);
    else setFindings((f) => ({ ...f, [kind]: on }));
  };
  const paper = selected !== null ? byId.get(selected) : undefined;
  const citeState = { loading: citations.isLoading, available: citations.data?.available ?? !citations.error };
  const citesNote = citations.isLoading ? "Loading citations…"
    : !citeState.available ? "Citations couldn't be read from OpenAlex right now." : null;

  const analyse = report.gaps ? "Re-analyse" : "Analyse";
  const noLines = !relations.length && !cites.length && !citations.isLoading;
  const empty = noLines ? (report.connections ? (
    <>
      <strong>No lines between these papers</strong>
      <span>They don't answer the same questions{citeState.available ? " or cite each other" : ""}.
        {" "}<b>{analyse}</b> (top right) looks for shared questions again.</span>
    </>
  ) : (
    <>
      <strong>Not compared yet</strong>
      <span><b>{analyse}</b> (top right) finds the questions these papers answer in common.</span>
    </>
  )) : undefined;
  const loose = citesShown ? "Not linked to the others" : "No shared findings · citations hidden";

  return (
    <div className="map-view"><div className={`map-inner is-${mode}`}>
      <header className="map-bar">
        <div className="map-bar-text">
          <h2>Paper map</h2>
          <p>Each dot is a paper. Lines join papers that answer the same question, or that cite each other.</p>
        </div>
        <div className="map-switch" role="group" aria-label="Show as">
          <button type="button" aria-pressed={mode === "map"} onClick={() => setMode("map")}>Map</button>
          <button type="button" aria-pressed={mode === "list"} onClick={() => setMode("list")}>
            List <span className="map-count">{relations.length + cites.length}</span>
          </button>
        </div>
      </header>

      {mode === "map" ? (
        <div className="map-body">
          <MapCanvas papers={papers} byId={byId} relations={shownRelations} cites={shownCites} placeBy={placeBy}
                     trayCaption={loose} selected={selected} onSelect={setSelected} onOpen={onOpen} empty={empty} />
          <aside className="map-inspector" aria-label={paper ? "Selected paper" : "Key"}>
            {paper
              ? <MapPaper key={paper.paper_id} paper={paper} byId={byId} relations={relations} cites={cites}
                          citesShown={citesShown} onSelect={setSelected} onShowCites={() => setCitesOn(true)}
                          onOpen={onOpen} onClose={() => setSelected(null)} />
              : <MapKey papers={papers} relations={relations} cites={cites} citeState={citeState}
                        filters={filters} onToggle={toggle} />}
          </aside>
        </div>
      ) : (
        <MapList relations={relations} cites={cites} byId={byId} citesNote={citesNote} onOpen={onOpen} />
      )}
    </div></div>
  );
}
