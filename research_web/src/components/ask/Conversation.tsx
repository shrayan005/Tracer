import { ArrowRight, ChevronDown, FilePlus2, MessageSquare, MoreHorizontal, Plus, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { isAbort } from "../../api/client";
import { useAsk, useChat, useChats, useDeleteChat, useTopic } from "../../api/queries";
import { relativeDate } from "../../lib/format";
import { applyEvent, type Live } from "../../lib/liveAnswer";
import type { OpenPaper } from "../CitationChip";
import { Composer } from "../Composer";
import { ErrorNotice } from "../ErrorNotice";
import { Menu } from "../Menu";
import { useToast } from "../Toast";
import { AgentTrace } from "./AgentTrace";
import { AnswerBlock } from "./AnswerView";
import { LiveAnswer } from "./LiveAnswer";
import { ThinkingSteps } from "./ThinkingSteps";
import { useAnswerDetail } from "./useAnswerDetail";

type Props = { topicId: number; onOpen: OpenPaper; prepared: number; papers: number };

const MODES = { short: "Short", detailed: "Detailed", agent: "Agent" } as const;

/** "10 papers", and how many of them have text to search when that is not all of them. */
const paperCount = (papers: number, prepared: number) =>
  `${papers} ${papers === 1 ? "paper" : "papers"}${prepared < papers ? ` (${prepared} with text to search)` : ""}`;

export function Conversation({ topicId, onOpen, prepared, papers }: Props) {
  const [search, setSearch] = useSearchParams();
  const chatId = search.get("chat") ? Number(search.get("chat")) : null;
  const chats = useChats(topicId);
  const chat = useChat(chatId);
  const ask = useAsk(topicId);
  const remove = useDeleteChat();
  const toast = useToast();
  const [question, setQuestion] = useState("");
  const [detail, setDetail] = useAnswerDetail();               // Short / Detailed / Agent, remembered in this browser
  const [live, setLive] = useState<Live | null>(null);        // the answer being streamed, until it is typed out
  const bottom = useRef<HTMLDivElement>(null);
  const asking = useRef<AbortController | null>(null);         // stops the answer being streamed

  // leaving the tab (or the topic) stops the answer: the request closes, and the server stops its LLM calls
  useEffect(() => () => asking.current?.abort(), []);

  /** Change the URL's query (the open chat, the view) and keep the rest of it. */
  const editSearch = (edit: (next: URLSearchParams) => void) => {
    const next = new URLSearchParams(search);
    edit(next);
    setSearch(next);
  };
  const openChat = (id: number | null) => editSearch((next) => { if (id) next.set("chat", String(id)); else next.delete("chat"); });
  const addPdf = () => editSearch((next) => { next.set("view", "uploads"); next.delete("chat"); });  // the file button in the box

  // the saved question + answer stay hidden while the live copy is still typing them out
  const hidden = new Set(live?.result ? [live.result.question.id, live.result.answer.id] : []);
  const messages = (chat.data?.messages ?? []).filter((m) => !hidden.has(m.id));
  // braces on purpose: newer browsers return a Promise from scrollIntoView, and an effect may only return a cleanup
  const scrollDown = useCallback(() => { bottom.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, []);
  const typedOut = useCallback(() => setLive(null), []);       // the live copy hands over to the saved message
  const step = live?.stage?.step;
  const sentences = live?.sentences.length;
  useEffect(() => { scrollDown(); }, [messages.length, step, sentences, scrollDown]);

  const send = (text: string) => {
    if (text.length < 3 || ask.isPending) return;
    asking.current?.abort();
    const controller = new AbortController();
    asking.current = controller;
    setLive({ question: text, stage: null, sentences: [] });
    setQuestion("");
    ask.mutate({ question: text, chat_id: chatId, detail, signal: controller.signal,
                 onEvent: (event) => setLive((l) => l && applyEvent(l, event)) }, {
      onSuccess: (result) => {
        if (result.chat_id !== chatId) openChat(result.chat_id);
        const parts = result.answer.answer?.parts ?? [];
        // the saved answer is the truth: the live copy finishes typing IT, then hands over to the saved message
        setLive((l) => (l && parts.length ? { ...l, result, sentences: parts.map((p) => ({ text: p.text, part: p })) } : null));
      },
      onError: (error) => {
        if (isAbort(error)) return;                              // stopped on purpose: nothing to show
        setLive(null);
        setQuestion(text);                                       // give the question back to edit and retry
      },
      onSettled: () => { if (asking.current === controller) asking.current = null; },
    });
  };

  const chatList = chats.data ?? [];
  const current = chatId ? chatList.find((c) => c.id === chatId)?.title ?? "Chat" : "New chat";
  const empty = !messages.length && !live;

  return (
    <div className="ask">
      {/* "Chat: <title> ⌄" picks a chat; "New chat" and "⋯" (delete) only matter while a saved chat is open */}
      <div className="ask-head">
        <Menu className="ask-chat-picker" items={[
          { label: "New chat", icon: Plus, active: !chatId, onSelect: () => openChat(null) },
          ...(chatList.length ? ["divider" as const, { heading: `Chats in this topic · ${chatList.length}` }] : []),
          ...chatList.map((c) => ({ label: c.title, hint: relativeDate(c.updated_at), icon: MessageSquare,
                                    active: c.id === chatId, onSelect: () => openChat(c.id) })),
        ]}>
          <span className="ask-chat-kicker">Chat</span>
          <span className="ask-chat-title">{current}</span>
          <ChevronDown size={14} />
        </Menu>
        <span className="ask-scope hide-medium">Answers use only this topic's {paperCount(papers, prepared)}</span>
        <span className="spacer" />
        {chatId && (
          <>
            <button className="ask-head-button" onClick={() => openChat(null)}>
              <Plus size={15} /> New chat
            </button>
            <Menu align="right" className="icon-button" title="More actions for this chat" items={[
              { label: "Delete this chat", icon: Trash2, danger: true,
                onSelect: () => remove.mutate(chatId, { onSuccess: () => { openChat(null); toast("Chat deleted"); } }) },
            ]}>
              <MoreHorizontal size={17} />
            </Menu>
          </>
        )}
      </div>

      <div className="ask-scroll">
        <div className="ask-column">
          {empty && <Intro topicId={topicId} papers={paperCount(papers, prepared)} onPick={send} />}
          {messages.map((m) => m.role === "user"
            ? <Question key={m.id} text={m.content} at={m.created_at} />
            : <AnswerBlock key={m.id} message={m} onOpen={onOpen} />)}
          {live && (
            <>
              <Question text={live.question} />
              {live.sentences.some((s) => !s.dropped && s.text)
                ? <LiveAnswer live={live} onOpen={onOpen} onTyped={typedOut} onGrow={scrollDown} />
                : live.agentSteps?.length || detail === "agent"
                  ? <AgentTrace steps={live.agentSteps ?? []} working />
                  : <ThinkingSteps stage={live.stage} />}
            </>
          )}
          {ask.error && !isAbort(ask.error) && (
            <ErrorNotice error={ask.error} failed="Couldn't answer" limitHint="Your question is still in the box below." />
          )}
          <div ref={bottom} />
        </div>
      </div>

      <div className="ask-dock">
        <Composer value={question} onChange={setQuestion} onSubmit={() => send(question.trim())}
                  canSubmit={question.trim().length >= 3 && !ask.isPending} busy={ask.isPending}
                  submitLabel="Ask" showLabel maxLength={500} placeholder="Ask a question about these papers…"
                  leading={<button type="button" className="composer-add" title="Add your own PDF to this topic"
                                   aria-label="Add your own PDF to this topic" onClick={addPdf}><FilePlus2 size={17} /></button>}
                  tools={
                    <Menu up stacked align="right" className="composer-tool" title={`Answer mode: ${MODES[detail]}`} items={[
                      { heading: "Answer mode" },
                      { label: "Short", hint: "1–6 sentences · fastest", active: detail === "short",
                        onSelect: () => setDetail("short") },
                      { label: "Detailed", hint: "4–10 sentences, like a short review · ~2× tokens",
                        active: detail === "detailed", onSelect: () => setDetail("detailed") },
                      { label: "Agent", hint: "Plans its own searches, reads sections and re-checks · slower, ~3–6× tokens",
                        active: detail === "agent", onSelect: () => setDetail("agent") },
                    ]}>
                      {MODES[detail]} <ChevronDown size={14} />
                    </Menu>
                  } />
        <p className="ask-dock-hint">Enter to ask · Shift+Enter for a new line</p>
      </div>
    </div>
  );
}

/** A question, set as the heading of its answer (a notebook entry, not a chat bubble). */
function Question({ text, at }: { text: string; at?: string }) {
  const when = at ? new Date(at) : null;
  return (
    <header className="ask-q">
      <span className="ask-eyebrow">
        Question{when && <> · <time dateTime={at}>{relativeDate(at!)}, {when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time></>}
      </span>
      <h3 className="ask-q-text">{text}</h3>
    </header>
  );
}

/** A new chat: what Ask does in one line, and first questions to try (from what this topic holds). */
function Intro({ topicId, papers, onPick }: { topicId: number; papers: string; onPick: (q: string) => void }) {
  const topic = useTopic(topicId).data;
  const first = topic?.papers?.[0];
  const ideas = [
    { title: "What are the main findings across these papers?", hint: "one answer, every claim cited" },
    (topic?.connections ?? []).some((c) => c.relation !== "agree")
      ? { title: "Where do these papers disagree, and why?", hint: "the conflicts, side by side" } : null,
    first ? { title: `What did ${first.in_text.replace(/[()]/g, "")} find?`, hint: "the top-ranked paper" } : null,
    { title: "What limitations do the authors mention?", hint: "straight from the papers" },
  ].filter((idea): idea is { title: string; hint: string } => idea !== null);
  return (
    <section className="ask-intro">
      <h2 className="ask-intro-title">Ask about these papers</h2>
      <p className="ask-intro-text">
        Answers use only this topic's {papers}. Every sentence links to the passage it comes from, and each quote is
        checked against its paper before it is shown.
      </p>
      <h3 className="ask-eyebrow ask-intro-label">Suggested questions</h3>
      <ul className="ask-suggestions">
        {ideas.map((idea) => (
          <li key={idea.title}>
            <button type="button" className="ask-suggestion" onClick={() => onPick(idea.title)}>
              <span className="ask-suggestion-text">{idea.title}</span>
              <span className="ask-suggestion-hint">{idea.hint}</span>
              <ArrowRight size={15} className="ask-suggestion-go" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
