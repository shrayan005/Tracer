import { AlertTriangle, Check, Copy, Loader2 } from "lucide-react";
import type { Answer, AnswerPart, ChatMessageInfo, Citation } from "../../api/types";
import { bareCitation, capitalize } from "../../lib/format";
import { reveal, type Typing } from "../../lib/liveAnswer";
import { CitationChip, type OpenPaper } from "../CitationChip";
import { useToast } from "../Toast";
import { AgentTrace } from "./AgentTrace";
import { splitLastWord } from "./answerText";

/** What AnswerView shows of an answer: a saved Answer has all of it, a live one only parts, steps and `answered`. */
export type AnswerContent = Pick<Answer, "parts" | "answered" | "missing" | "flags" | "steps">
  & Partial<Pick<Answer, "passages_searched">>;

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
  if (!message.answer) return <article className="ask-answer"><p className="ask-prose">{message.content}</p></article>;
  return <AnswerView answer={message.answer} onOpen={onOpen} />;
}

/** An answer: saved (whole), or live (being typed out, `live` set). Both look the same once typed: the prose in
 *  the reading serif with small source numbers, the numbered sources under it, then one quiet line of facts. */
export function AnswerView({ answer, onOpen, live }: { answer: AnswerContent; onOpen: OpenPaper; live?: Typing }) {
  const toast = useToast();
  const shownParts = reveal(answer.parts ?? [], live);
  const parts = shownParts.map((s) => s.part);
  const { sources, numberOf } = numberSources(parts);
  const flagged = parts.filter((p) => p.flags?.length).length;
  const copy = async () => {
    const text = parts.map((p) => `${p.text}${numberOf(p) ? ` [${numberOf(p)}]` : ""}`).join(" ")
      + (sources.length ? "\n\n" + sources.map((s) => `[${s.n}] ${s.citation.label}`
          + `${s.citation.uploaded ? ` (your PDF${s.citation.filename ? ` ${s.citation.filename}` : ""})` : ""}: “${s.quotes[0]}”`).join("\n") : "");
    try { await navigator.clipboard.writeText(text); toast("Answer copied with its sources"); } catch { /* blocked */ }
  };
  const searched = answer.passages_searched;

  return (
    <article className="ask-answer" aria-busy={!!live}>
      {!!answer.steps?.length && <AgentTrace steps={answer.steps} />}
      {!answer.answered && !parts.length && (
        <div className="ask-declined">
          <strong>These papers don't answer this.</strong>
          {answer.missing && <span> {capitalize(answer.missing)}</span>}
        </div>
      )}
      {parts.length > 0 && (
        <p className="ask-prose">
          {parts.map((p, i) => {
            const n = numberOf(p);
            const [head, last] = splitLastWord(shownParts[i].text);
            return (
              <span key={i} className={p.flags?.length ? "ask-flagged" : undefined}>
                {head}
                {/* the sentence's last word and its marks never part at a line end (no lone "4" on the next line) */}
                <span className="ask-nowrap">
                  {last}
                  {n && p.citation && (
                    <CitationChip citation={p.citation} onOpen={onOpen} label={`Source ${n}: ${p.citation.label}`}>{n}</CitationChip>
                  )}
                  {!!p.flags?.length && (
                    <span className="ask-flag-mark" title={p.flags.join("\n")} aria-label={`Check failed: ${p.flags.join("; ")}`}>
                      <AlertTriangle size={12} />
                    </span>
                  )}
                </span>{" "}
              </span>
            );
          })}
          {live && <span className="caret" aria-hidden />}
        </p>
      )}
      {answer.answered && answer.missing && (
        <p className="ask-missing"><span className="ask-missing-label">Not covered by these papers</span> {capitalize(answer.missing)}</p>
      )}
      {sources.length > 0 && (
        <section className="ask-sources" aria-label="Sources">
          <h4 className="ask-eyebrow">Sources</h4>
          <ol>
            {sources.map((s) => (
              <li key={s.n}>
                <button className={s.flagged ? "ask-source is-flagged" : "ask-source"}
                        title={s.citation.uploaded ? "Open this passage in your PDF" : "Open this passage in the paper"}
                        onClick={(e) => onOpen(s.citation.rank ?? null, s.citation, e.currentTarget)}>
                  <span className="ask-source-n">{s.n}</span>
                  <span className="ask-source-body">
                    <span className="ask-source-head">
                      <span className="ask-source-label">{bareCitation(s.citation.label)}</span>
                      <span className="ask-source-section">{capitalize(s.citation.section)}</span>
                      {s.citation.uploaded && (
                        <span className="pill pill-brand ask-source-pdf" title={s.citation.filename ?? "your uploaded PDF"}>
                          your PDF{s.citation.filename ? ` · ${s.citation.filename}` : ""}
                        </span>
                      )}
                    </span>
                    {s.quotes.map((q) => <span key={q} className="ask-source-quote">“{q}”</span>)}
                    {s.flagged && (
                      <span className="ask-source-flag"><AlertTriangle size={12} /> A check failed on the sentence citing this: see the mark in the answer</span>
                    )}
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </section>
      )}
      <footer className="ask-answer-foot">
        {live ? (
          <span className="ask-fact"><Loader2 size={13} className="spin" /> Writing · each quote is checked as its sentence ends</span>
        ) : (
          <>
            {sources.length > 0 && (flagged
              ? <span className="ask-fact is-warn"><AlertTriangle size={13} /> {flagged} {flagged === 1 ? "sentence" : "sentences"} failed a check</span>
              : <span className="ask-fact is-ok"><Check size={13} /> Quotes checked against the papers</span>)}
            {!!searched && <span className="ask-fact">{sources.length > 0 && <span className="ask-sep" aria-hidden>·</span>}{searched} passages searched</span>}
            <span className="spacer" />
            {parts.length > 0 && (
              <button className="ask-tool" onClick={copy} title="Copy the answer with its sources">
                <Copy size={13} /> Copy
              </button>
            )}
          </>
        )}
      </footer>
      {!live && !!answer.flags?.length && (
        <ul className="ask-notes">{answer.flags.map((f) => <li key={f}>{capitalize(f)}</li>)}</ul>
      )}
    </article>
  );
}
