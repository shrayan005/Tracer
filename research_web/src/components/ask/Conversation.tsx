import { ChevronDown, FilePlus2, MessageSquare, MoreHorizontal, Plus, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { isAbort } from "../../api/client";
import { useAsk, useChat, useChats, useDeleteChat, useTopic } from "../../api/queries";
import { applyEvent, type Live } from "../../lib/liveAnswer";
import type { OpenPaper } from "../CitationChip";
import { Composer } from "../Composer";
import { ErrorNotice } from "../ErrorNotice";
import { Menu } from "../Menu";
import { OptionCard } from "../OptionCard";
import { useToast } from "../Toast";
import { AgentTrace } from "./AgentTrace";
import { AnswerBlock } from "./AnswerView";
import { LiveAnswer } from "./LiveAnswer";
import { ThinkingSteps } from "./ThinkingSteps";
import { useAnswerDetail } from "./useAnswerDetail";

type Props = { topicId: number; onOpen: OpenPaper; prepared: number; papers: number };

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
  const addPdf = () => editSearch((next) => { next.set("view", "uploads"); next.delete("chat"); });  // "+" in the box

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

  const current = chatId ? (chats.data ?? []).find((c) => c.id === chatId)?.title ?? "Chat" : "New chat";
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
  ].filter((idea): idea is { title: string; hint: string } => idea !== null);
  return <OptionCard title="How do you want to start?" options={ideas} onPick={(i) => onPick(ideas[i].title)} />;
}
