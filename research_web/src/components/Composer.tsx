import { ArrowUp, Loader2 } from "lucide-react";
import { useEffect, useRef } from "react";

type Props = {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  canSubmit: boolean;
  submitLabel: string;
  placeholder?: string;
  busy?: boolean;
  maxLength?: number;
  autoFocus?: boolean;
  inputRef?: React.RefObject<HTMLTextAreaElement>;
  leading?: React.ReactNode;          // left of the text (the "+")
  tools?: React.ReactNode;            // right of the text, before the send button (e.g. paper count)
  ariaLabel?: string;
  showLabel?: boolean;                // the send button shows submitLabel as text ("Ask ↑"), not just the arrow
};

/** The one input box of the app (New research, Ask): rounded, "+" on the left, a round ↑ on the right.
 *  Enter sends, Shift+Enter makes a new line, and it grows with the text. */
export function Composer({ value, onChange, onSubmit, canSubmit, submitLabel, placeholder, busy, maxLength, autoFocus,
                           inputRef, leading, tools, ariaLabel, showLabel }: Props) {
  const own = useRef<HTMLTextAreaElement>(null);
  const box = inputRef ?? own;

  useEffect(() => {                                      // grow with the text, up to the CSS max-height
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [value, box]);

  const send = () => { if (canSubmit) onSubmit(); };
  return (
    <form className="composer" onSubmit={(e) => { e.preventDefault(); send(); }}>
      {leading}
      <textarea ref={box} rows={1} value={value} maxLength={maxLength} autoFocus={autoFocus}
                placeholder={placeholder} aria-label={ariaLabel ?? placeholder}
                onChange={(e) => onChange(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
      {tools}
      <button className={showLabel ? "send-button send-button-labelled" : "send-button"} disabled={!canSubmit}
              aria-label={submitLabel} title={submitLabel}>
        {showLabel && <span>{submitLabel}</span>}
        {busy ? <Loader2 size={showLabel ? 15 : 16} className="spin" /> : <ArrowUp size={showLabel ? 15 : 17} />}
      </button>
    </form>
  );
}
