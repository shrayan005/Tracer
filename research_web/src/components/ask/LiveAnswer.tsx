import { useEffect } from "react";
import type { AnswerPart } from "../../api/types";
import { typedLength, type Live } from "../../lib/liveAnswer";
import type { OpenPaper } from "../CitationChip";
import { AnswerView, type AnswerContent } from "./AnswerView";
import { useTypewriter } from "./useTypewriter";

/** The streamed answer, typed out smoothly (SSE step 5). Calls onTyped once the saved answer has arrived AND is
 *  fully shown, and onGrow every ~120 characters (to keep it in view). Pass stable callbacks (useCallback). */
export function LiveAnswer({ live, onOpen, onTyped, onGrow }: {
  live: Live; onOpen: OpenPaper; onTyped: () => void; onGrow: () => void;
}) {
  const visible = live.sentences.filter((s) => !s.dropped && s.text);
  const parts: AnswerPart[] = visible.map((s) => s.part ?? { text: s.text, flags: [] });
  const total = typedLength(parts);
  const shown = useTypewriter(total);
  const done = shown >= total && !!live.result;
  const lines = Math.floor(shown / 120);
  useEffect(() => { if (done) onTyped(); }, [done, onTyped]);
  useEffect(() => { onGrow(); }, [lines, onGrow]);
  const answer: AnswerContent = { parts, answered: true, steps: live.agentSteps ?? [] };
  return <AnswerView answer={answer} onOpen={onOpen} live={{ shown, checked: visible.map((s) => !!s.part) }} />;
}
