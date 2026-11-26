import { AlertTriangle, Check, ChevronDown, Copy, FilePlus2, Loader2, MessageSquare, MoreHorizontal, Plus, Sparkle, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { type AnswerDetail, isActive, useAsk, useChat, useChats, useDeleteChat, useJobs, usePrepare, useReadiness, useTopic } from "../api/queries";
import type { AgentStepInfo, Answer, AnswerPart, AskStage, ChatMessageInfo, Citation } from "../api/types";
import { applyEvent, reveal, typedLength, type Live, type Typing } from "../lib/liveAnswer";
import { Composer } from "./Composer";
import { Menu } from "./Menu";
import { OptionCard } from "./OptionCard";
import { useToast } from "./Toast";

export type OpenPaper = (rank: number | null, citation?: Citation) => void;   // rank null: your uploaded PDF
type Props = { topicId: number; onOpen: OpenPaper };

/** Ask this topic's papers. Answers come only from them; every sentence cites a passage whose quote was checked. */
export function AskView({ topicId, onOpen }: Props) {
  const readiness = useReadiness(topicId);
  if (readiness.isPending) return <div className="ask"><div className="thread"><div className="thread-inner"><Loader2 size={16} className="spin muted" /></div></div></div>;
  if (readiness.error) return <div className="empty"><strong>Can't ask here</strong>{readiness.error.message}</div>;
  if (!readiness.data.prepared) return <Prepare topicId={topicId} />;
  return <Conversation topicId={topicId} onOpen={onOpen} prepared={readiness.data.prepared} papers={readiness.data.papers} />;
}

/** Not prepared yet. Preparing is part of the RESEARCH RUN (after its results are saved) and continues by itself
 *  when Gemini's limit or the run's time stops it, so this tab mostly just shows where it is. Only two cases ask
 *  anything of you: a topic researched before this existed (started once by itself), and giving up after all
 *  automatic tries (then "Try again"). */
function Prepare({ topicId }: { topicId: number }) {
  const prepare = usePrepare(topicId);
  const jobs = useJobs();
  const mine = (jobs.data ?? []).filter((j) => j.topic_id === topicId || j.params.topic_id === topicId);
  const running = mine.find(isActive);
  const lastIndex = mine.filter((j) => j.kind === "index").sort((a, b) => b.id - a.id)[0];
  const gaveUp = !running && !prepare.isPending && (lastIndex?.status === "failed" || !!prepare.error);
  const noText = !running && !prepare.isPending && lastIndex?.status === "done";   // finished, nothing to search
  const started = useRef(false);

  useEffect(() => {          // old topics only: nothing ran for this topic yet -> start once, by itself
    if (!jobs.isSuccess || running || lastIndex || started.current || prepare.isPending || prepare.error) return;
    started.current = true;
    prepare.mutate();
  }, [jobs.isSuccess, running, lastIndex, prepare]);

  const waitUntil = running?.kind === "index" && typeof running.params.not_before === "string"
    ? new Date(running.params.not_before) : null;
  const waiting = waitUntil !== null && waitUntil.getTime() > Date.now();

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
            {waiting ? `Gemini's free limit was reached: it continues by itself at ${waitUntil!.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
              : running && running.kind !== "index" ? "Finishing the research, then preparing…"
              : "Preparing…"}
            {running && <Link className="link-button" to={`/app/new?job=${running.id}`}>follow the steps</Link>}
          </p>
        </>
      )}
    </div>
  );
}

function Conversation({ topicId, onOpen, prepared, papers }: Props & { prepared: number; papers: number }) {
  const [search, setSearch] = useSearchParams();
  const chatId = search.get("chat") ? Number(search.get("chat")) : null;
  const chats = useChats(topicId);
  const chat = useChat(chatId);
  const ask = useAsk(topicId);
  const remove = useDeleteChat();
  const toast = useToast();
  const [question, setQuestion] = useState("");
  const [detail, setDetail] = useAnswerDetail();               // Short / Detailed, remembered in this browser
  const [live, setLive] = useState<Live | null>(null);        // the answer being streamed, until it is typed out
  const bottom = useRef<HTMLDivElement>(null);

  const openChat = (id: number | null) => {
    const next = new URLSearchParams(search);
    if (id) next.set("chat", String(id)); else next.delete("chat");
    setSearch(next);
  };
  // the saved question + answer stay hidden while the live copy is still typing them out
  const hidden = new Set(live?.result ? [live.result.question.id, live.result.answer.id] : []);
  const messages = (chat.data?.messages ?? []).filter((m) => !hidden.has(m.id));
  const scrollDown = () => bottom.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  // braces on purpose: newer browsers return a Promise from scrollIntoView, and an effect may only return a cleanup
  useEffect(() => { scrollDown(); }, [messages.length, live?.stage?.step, live?.sentences.length]);

  const send = (text: string) => {
    if (text.length < 3 || ask.isPending) return;
    setLive({ question: text, stage: null, sentences: [] });
    setQuestion("");
    ask.mutate({ question: text, chat_id: chatId, detail, onEvent: (event, data) => setLive((l) => l && applyEvent(l, event, data)) }, {
      onSuccess: (result) => {
        if (result.chat_id !== chatId) openChat(result.chat_id);
        const parts = result.answer.answer?.parts ?? [];
        // the saved answer is the truth: the live copy finishes typing IT, then hands over to the saved message
        setLive((l) => (l && parts.length ? { ...l, result, sentences: parts.map((p) => ({ text: p.text, part: p })) } : null));
      },
      onError: () => { setLive(null); setQuestion(text); },   // give the question back to edit and retry
    });
  };

  const current = chatId ? (chats.data ?? []).find((c) => c.id === chatId)?.title ?? "Chat" : "New chat";
  const addPdf = () => {                                         // "+" in the box: add your own PDF (Uploads view)
    const next = new URLSearchParams(search);
    next.set("view", "uploads");
    next.delete("chat");
    setSearch(next);
  };
  const empty = !messages.length && !live;

  return (
    <div className="ask">
      {/* like the screenshot's "New chat ⌄  … + ⋯": pick a chat, start one, or delete this one */}
      <div className="sub-head">
        <Menu className="page-title-button sub-title" items={[
          { label: "New chat", icon: Plus, active: !chatId, onSelect: () => openChat(null) },
          ...((chats.data ?? []).length ? ["divider" as const, { heading: "Chats in this topic" }] : []),
          ...(chats.data ?? []).map((c) => ({ label: c.title, icon: MessageSquare, active: c.id === chatId, onSelect: () => openChat(c.id) })),
        ]}>
          <span className="page-title-text">{current}</span><ChevronDown size={15} />
        </Menu>
        <span className="muted ask-note hide-small">
          Answers use only these papers{prepared < papers ? ` · ${prepared} of ${papers} have text` : ""}
        </span>
        <span className="spacer" />
        <button className="icon-button" title="New chat" aria-label="New chat" onClick={() => openChat(null)}><Plus size={17} /></button>
        {chatId && (
          <Menu align="right" className="icon-button" title="More" items={[
            { label: "Delete this chat", icon: Trash2, danger: true,
              onSelect: () => remove.mutate(chatId, { onSuccess: () => { openChat(null); toast("Chat deleted"); } }) },
          ]}>
            <MoreHorizontal size={17} />
          </Menu>
        )}
      </div>

      <div className="thread">
        <div className="thread-inner">
          {empty && (
            <div className="intro">
              <h2 className="intro-title">Ask these papers anything</h2>
              <p>Answers come only from this topic's papers. Every sentence cites the exact passage it came from, and
                Tracer checks each quote against the paper before showing it.</p>
              <p>Choose a question below, or ask your own.</p>
            </div>
          )}
          {messages.map((m) => m.role === "user"
            ? <div key={m.id} className="question">{m.content}</div>
            : <AnswerBlock key={m.id} message={m} onOpen={onOpen} />)}
          {live && (
            <>
              <div className="question">{live.question}</div>
              {live.sentences.some((s) => !s.dropped && s.text)
                ? <LiveAnswer live={live} onOpen={onOpen} onTyped={() => setLive(null)} onGrow={scrollDown} />
                : live.agentSteps?.length || detail === "agent"
                  ? <AgentTrace steps={live.agentSteps ?? []} working />
                  : <ThinkingSteps stage={live.stage} />}
            </>
          )}
          {ask.error && <AskError error={ask.error} />}
          <div ref={bottom} />
        </div>
      </div>

      <div className="dock">
        {empty && !question && <Suggestions topicId={topicId} onPick={send} />}
        <Composer value={question} onChange={setQuestion} onSubmit={() => send(question.trim())}
                  canSubmit={question.trim().length >= 3 && !ask.isPending} busy={ask.isPending}
                  submitLabel="Ask" maxLength={500} placeholder="Ask about these papers…"
                  leading={<button type="button" className="composer-add" title="Add your own PDF" aria-label="Add your own PDF"
                                   onClick={addPdf}><FilePlus2 size={17} /></button>}
                  tools={
                    <Menu up stacked align="right" className="composer-tool" title="Answer mode" items={[
                      { heading: "Answer mode" },
                      { label: "Short", hint: "1–6 sentences · fastest", active: detail === "short",
                        onSelect: () => setDetail("short") },
                      { label: "Detailed", hint: "4–10 sentences, like a short review · ~2× tokens",
                        active: detail === "detailed", onSelect: () => setDetail("detailed") },
                      { label: "Agent", hint: "Plans its own searches, reads sections and re-checks · slower, ~3–6× tokens",
                        active: detail === "agent", onSelect: () => setDetail("agent") },
                    ]}>
                      {{ short: "Short", detailed: "Detailed", agent: "Agent" }[detail]} <ChevronDown size={14} />
                    </Menu>
                  } />
        <p className="composer-hint">Every sentence cites a passage, and Tracer checks each quote against the paper.</p>
      </div>
    </div>
  );
}

/** First questions to try, from what this topic holds: the numbered card above the box. */
function Suggestions({ topicId, onPick }: { topicId: number; onPick: (q: string) => void }) {
  const topic = useTopic(topicId).data;
  const first = topic?.papers?.[0];
  const ideas = [
    { title: "What are the main findings across these papers?", hint: "one answer, every claim cited" },
    (topic?.connections ?? []).some((c) => c.relation !== "agree")
      ? { title: "Where do these papers disagree, and why?", hint: "the conflicts, side by side" } : null,
    first ? { title: `What did ${first.in_text.replace(/[()]/g, "")} find?`, hint: "the top-ranked paper" } : null,
    { title: "What limitations do the authors mention?", hint: "straight from the papers" },
  ].filter(Boolean) as { title: string; hint: string }[];
  return <OptionCard title="How do you want to start?" options={ideas} onPick={(i) => onPick(ideas[i].title)} />;
}

const STEPS = ["searching", "reading", "writing", "checking"] as const;

/** The answer's steps as the server reports them (streamed), with its real numbers. Time shows on the step
 *  that is running, so a slow LLM looks slow instead of pretending. */
function ThinkingSteps({ stage }: { stage: AskStage | null }) {
  const at = stage ? STEPS.indexOf(stage.step) : 0;     // before the first event: the search is starting
  const seconds = useSeconds(at);
  const label = (step: (typeof STEPS)[number]) => {
    if (step === "searching") return stage?.step === "searching" ? `Searching ${stage.papers} papers` : "Searching your papers";
    if (step === "reading") {
      if (stage?.step !== "reading") return "Reading the best passages";
      return stage.passages ? `Reading ${stage.passages} passages from ${stage.papers} ${stage.papers === 1 ? "paper" : "papers"}`
                            : "No passage matches the question";
    }
    return step === "writing" ? "Writing the answer" : "Checking every quote";
  };
  return (
    <ol className="thinking" aria-live="polite">
      {STEPS.map((step, i) => (
        <li key={step} className={i < at ? "done" : i === at ? "now" : ""}>
          {i < at ? <Check size={13} /> : i === at ? <Loader2 size={13} className="spin" /> : <span className="dot" />}
          {" "}{label(step)}
          {i === at && seconds >= 2 && <span className="thinking-time">{seconds} s</span>}
        </li>
      ))}
    </ol>
  );
}

/** Whole seconds since `key` last changed. */
function useSeconds(key: unknown): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    setSeconds(0);
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 500);
    return () => clearInterval(timer);
  }, [key]);
  return seconds;
}

// ---------- the answer while it streams (SSE step 5) ----------

/** The streamed answer, typed out smoothly. Calls onTyped once the saved answer has arrived AND is fully shown. */
function LiveAnswer({ live, onOpen, onTyped, onGrow }: { live: Live; onOpen: OpenPaper; onTyped: () => void; onGrow: () => void }) {
  const visible = live.sentences.filter((s) => !s.dropped && s.text);
  const parts: AnswerPart[] = visible.map((s) => s.part ?? { text: s.text, flags: [] });
  const total = typedLength(parts);
  const shown = useTypewriter(total);
  const typed = shown >= total;
  useEffect(() => { if (typed && live.result) onTyped(); }, [typed, live.result]);   // eslint-disable-line
  useEffect(() => { onGrow(); }, [Math.floor(shown / 120)]);                       // eslint-disable-line
  const answer = { parts, answered: true, passages_searched: 0, steps: live.agentSteps ?? [] } as Answer;
  return <AnswerView answer={answer} onOpen={onOpen} live={{ shown, checked: visible.map((s) => !!s.part) }} />;
}

/** How many characters to show: catches up with `total` a few characters per frame, faster when far behind.
 *  Gemini sends ~14 tokens per piece (measured in step 3): without this the text would jump in blocks. */
function useTypewriter(total: number): number {
  const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const [shown, setShown] = useState(0);
  const target = useRef(total);
  target.current = total;
  useEffect(() => {
    if (reduced) return;
    let frame = 0;
    const tick = () => {
      setShown((s) => {
        const behind = target.current - s;
        return behind <= 0 ? s : Math.min(target.current, s + Math.max(2, Math.ceil(behind / 25)));
      });
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [reduced]);
  return reduced ? total : shown;
}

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
  return { sources: [...byChunk.values()], numberOf: (p) => (p.citation ? byChunk.get(p.citation.chunk_id)!.n : null) };
}

function AnswerBlock({ message, onOpen }: { message: ChatMessageInfo; onOpen: OpenPaper }) {
  if (!message.answer) return <div className="answer"><p>{message.content}</p></div>;
  return <AnswerView answer={message.answer} onOpen={onOpen} />;
}

/** An answer: saved (whole), or live (being typed out, `typing` set). Both look the same once typed. */
function AnswerView({ answer, onOpen, live }: { answer: Answer; onOpen: OpenPaper; live?: Typing }) {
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
                <span className="cite-wrap">
                  <button className={p.citation.uploaded ? "cite-num cite-num-pdf" : "cite-num"}
                          onClick={() => p.citation && onOpen(p.citation.rank ?? null, p.citation)}
                          aria-label={`Source ${n}: ${p.citation.label}${p.citation.uploaded ? " (your PDF)" : ""}`}>
                    {n}{p.citation.uploaded && <span className="cite-pdf">PDF</span>}
                  </button>
                  <span className="cite-pop" role="tooltip">
                    <span className="cite-pop-head">{p.citation.label} · {p.citation.section}
                      {p.citation.uploaded && <> · your PDF{p.citation.filename ? ` ${p.citation.filename}` : ""}</>}</span>
                    <span className="cite-pop-quote">“{p.citation.quote}”</span>
                    <span className="cite-pop-foot">{p.citation.uploaded ? "Click to open your PDF with this passage highlighted"
                                                     : "Click to open the paper with this passage highlighted"}</span>
                  </span>
                </span>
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
                    onClick={() => onOpen(s.citation.rank ?? null, s.citation)}>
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

function AskError({ error }: { error: Error }) {
  const quota = error instanceof ApiError && error.status === 429;
  const raw = quota ? error.message : `Couldn't answer: ${error.message}`;
  const text = /[.!?]$/.test(raw) ? raw : `${raw}.`;
  return (
    <div className={quota ? "notice" : "notice notice-error"} role="alert">
      <AlertTriangle size={16} />
      <span>{text.charAt(0).toUpperCase() + text.slice(1)}{quota && <span className="muted"> Your question is still in the box below.</span>}</span>
    </div>
  );
}

const DETAIL_KEY = "tracer.answerDetail";

/** The Short / Detailed choice, remembered in this browser only (storage may be blocked: then it's Short). */
function useAnswerDetail(): [AnswerDetail, (d: AnswerDetail) => void] {
  const [detail, setDetail] = useState<AnswerDetail>(() => {
    try { return localStorage.getItem(DETAIL_KEY) === "detailed" ? "detailed" : "short"; } catch { return "short"; }
  });
  const choose = (d: AnswerDetail) => {
    setDetail(d);
    try { localStorage.setItem(DETAIL_KEY, d); } catch { /* private window: just not remembered */ }
  };
  return [detail, choose];
}

const AGENT_ICONS: Record<AgentStepInfo["action"], string> = {
  search: "🔍", read_section: "📖", list_papers: "📋", answer: "✍️", check: "✓",
};

/** What the research agent did, step by step: open while it works, folded under a finished answer. */
function AgentTrace({ steps, working }: { steps: AgentStepInfo[]; working?: boolean }) {
  const list = (
    <ol className="agent-steps">
      {steps.map((s) => (
        <li key={s.n} className={s.action === "check" ? (s.result.includes("✓") ? "agent-step ok" : "agent-step warn")
                                                     : "agent-step"}>
          <span className="agent-icon" aria-hidden>{AGENT_ICONS[s.action]}</span>
          <span className="agent-body">
            <span className="agent-thought">{s.thought}</span>
            <span className="agent-meta">
              {s.input && <code>{s.input}</code>}
              <span>{s.result}</span>
            </span>
          </span>
        </li>
      ))}
      {working && (
        <li className="agent-step now">
          <Loader2 size={13} className="spin" />
          <span className="agent-thought">{steps.length ? "Deciding the next step…" : "Reading the question and the papers…"}</span>
        </li>
      )}
    </ol>
  );
  if (working) return <div className="agent-trace" aria-live="polite">{list}</div>;
  const searches = steps.filter((s) => s.action === "search" || s.action === "read_section").length;
  const answers = steps.filter((s) => s.action === "answer").length;
  return (
    <details className="agent-trace">
      <summary>How the agent worked · {searches} search{searches === 1 ? "" : "es"} and reads
        {answers > 1 ? ` · answered ${answers}× (the first failed a check)` : ""}</summary>
      {list}
    </details>
  );
}
