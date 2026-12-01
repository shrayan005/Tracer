import { AlertTriangle, Copy } from "lucide-react";
import type { Answer, AnswerPart, ChatMessageInfo, Citation } from "../../api/types";
import { reveal, type Typing } from "../../lib/liveAnswer";
import { CitationChip, type OpenPaper } from "../CitationChip";
import { useToast } from "../Toast";
import { AgentTrace } from "./AgentTrace";

/** What AnswerView shows of an answer: a saved Answer has all of it, a live one only parts, steps and `answered`. */
export type AnswerContent = Pick<Answer, "parts" | "answered" | "missing" | "flags" | "steps">;

type Source = { n: number; citation: Citation; quotes: string[]; flagged: boolean };

/** Number the sources of an answer: one number per passage, in order of first use. */
function numberSources(parts: AnswerPart[]): { sources: Source[]; numberOf: (p: AnswerPart) => number | null } {
  const byChunk = new Map<number, Source>();
  for (const p of parts) {
    if (!p.citation) continue;
    const known = byChunk.get(p.citation.chunk_id);
    if (known) {
      if (!known.quotes.includes(p.citation.quote)) known.quotes.push(p.citation.quote);
      known.flagged ||= !!p.flags?.length;
    } else {
      byChunk.set(p.citation.chunk_id, { n: byChunk.size + 1, citation: p.citation, quotes: [p.citation.quote],
                                         flagged: !!p.flags?.length });
    }
  }
  return { sources: [...byChunk.values()], numberOf: (p) => (p.citation ? byChunk.get(p.citation.chunk_id)?.n ?? null : null) };
}

/** A saved assistant message: its checked answer, or (an old or failed one) just its text. */
export function AnswerBlock({ message, onOpen }: { message: ChatMessageInfo; onOpen: OpenPaper }) {
  if (!message.answer) return <div className="answer"><p>{message.content}</p></div>;
  return <AnswerView answer={message.answer} onOpen={onOpen} />;
}

/** An answer: saved (whole), or live (being typed out, `live` set). Both look the same once typed. */
export function AnswerView({ answer, onOpen, live }: { answer: AnswerContent; onOpen: OpenPaper; live?: Typing }) {
  const toast = useToast();
  const shownParts = reveal(answer.parts ?? [], live);
  const parts = shownParts.map((s) => s.part);
  const { sources, numberOf } = numberSources(parts);
  const copy = async () => {
    const text = parts.map((p) => `${p.text}${numberOf(p) ? ` [${numberOf(p)}]` : ""}`).join(" ")
      + (sources.length ? "\n\n" + sources.map((s) => `[${s.n}] ${s.citation.label}`
          + `${s.citation.uploaded ? ` (your PDF${s.citation.filename ? ` ${s.citation.filename}` : ""})` : ""}: “${s.quotes[0]}”`).join("\n") : "");
    try { await navigator.clipboard.writeText(text); toast("Answer copied with its sources"); } catch { /* blocked */ }
  };

  return (
    <div className="answer" aria-busy={!!live}>
      {!!answer.steps?.length && <AgentTrace steps={answer.steps} />}
      {!answer.answered && !parts.length && (
        <p className="declined">These papers don't answer this{answer.missing ? `: ${answer.missing}` : "."}</p>
      )}
      <p className="answer-text">
        {parts.map((p, i) => {
          const n = numberOf(p);
          return (
            <span key={i} className={p.flags?.length ? "flagged" : undefined}>
              {shownParts[i].text}
              {n && p.citation && (
                <CitationChip citation={p.citation} onOpen={onOpen} label={`Source ${n}: ${p.citation.label}`}>{n}</CitationChip>
              )}
              {!!p.flags?.length && <span className="flag-mark" title={p.flags.join("\n")}><AlertTriangle size={13} /></span>}{" "}
            </span>
          );
        })}
        {live && <span className="caret" aria-hidden />}
      </p>
      {answer.answered && answer.missing && <p className="muted small">Not covered: {answer.missing}</p>}
      {sources.length > 0 && (
        <div className="sources">
          {sources.map((s) => (
            <button key={s.n} className={s.flagged ? "source flagged-source" : "source"}
                    onClick={(e) => onOpen(s.citation.rank ?? null, s.citation, e.currentTarget)}>
              <span className="source-n">{s.n}</span>
              <span className="source-body">
                <span className="source-head">
                  {s.citation.label} <span className="muted">· {s.citation.section}</span>
                  {s.citation.uploaded && (
                    <span className="pill pill-brand pill-inline" title={s.citation.filename ?? "your uploaded PDF"}>
                      your PDF{s.citation.filename ? ` · ${s.citation.filename}` : ""}
                    </span>
                  )}
                </span>
                <span className="source-quote">“{s.quotes[0]}”</span>
                {s.flagged && <span className="flag-text"><AlertTriangle size={12} /> a check failed: see the ⚠ in the answer</span>}
              </span>
            </button>
          ))}
        </div>
      )}
      {!live && (
        <div className="answer-actions">
          <button className="ghost-button" onClick={copy}><Copy size={13} /> Copy</button>
          {(answer.flags ?? []).map((f) => <span key={f} className="muted small">{f}</span>)}
        </div>
      )}
    </div>
  );
}
