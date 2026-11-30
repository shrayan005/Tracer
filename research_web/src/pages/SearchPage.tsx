import { FileText, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useSearch } from "../api/queries";
import { PageHeader } from "../layout/PageHeader";

/** Search passages across all your papers (meaning + keywords). No LLM: free and quick. */
export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const [text, setText] = useState(params.get("q") ?? "");
  const query = params.get("q") ?? "";
  const results = useSearch(query);

  useEffect(() => {                                   // search 400 ms after typing stops (and keep it in the URL)
    const timer = setTimeout(() => {
      if (text.trim() !== query) setParams(text.trim() ? { q: text.trim() } : {}, { replace: true });
    }, 400);
    return () => clearTimeout(timer);
  }, [text, query, setParams]);

  return (
    <>
      <PageHeader title="Search" />
      <div className="main-body">
        <div className="column">
          <h2 className="intro-title">Search your papers</h2>
          <p className="muted search-sub">Finds passages across every topic by meaning and keywords. No AI call, so it is free and instant.</p>
          <label className="composer search-box">
            <Search size={17} className="muted" />
            <input autoFocus aria-label="Search your papers" placeholder="Search your papers, e.g. “HMB” or “dose per day”"
                 value={text} onChange={(e) => setText(e.target.value)} />
          </label>
          {results.isFetching && <p className="muted">Searching…</p>}
          {results.error && <p className="error">{results.error.message}</p>}
          {results.data && !results.data.length && <p className="muted">Nothing found in your papers.</p>}
          <ul className="plain results">
            {(results.data ?? []).map((hit, i) => (
              <li key={i} className="result">
                <Link to={hit.rank ? `/app/topics/${hit.topic_id}/papers/${hit.rank}` : `/app/topics/${hit.topic_id}/uploads/${hit.paper_id}`}
                      className="result-title">
                  <FileText size={15} /> <span>{hit.title}</span>
                  {hit.uploaded && <span className="pill pill-brand pill-inline">your PDF</span>}
                </Link>
                <div className="muted result-meta">{hit.label} · {hit.section}</div>
                <p className="snippet"><Highlighted text={hit.snippet} /></p>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </>
  );
}

/** The backend marks matched words with \u0002 … \u0003: shown bold, safely (no HTML from the server). */
function Highlighted({ text }: { text: string }) {
  // eslint-disable-next-line no-control-regex -- these two control characters ARE the markers
  const parts = text.split(/\u0002|\u0003/);
  return <>{parts.map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : <span key={i}>{part}</span>))}…</>;
}
