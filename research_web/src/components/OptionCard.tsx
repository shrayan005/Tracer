import { useEffect } from "react";

export type Option = { title: string; hint?: string };
type Props = { title: string; options: Option[]; onPick: (index: number) => void; onSkip?: () => void };

/** "How do you want to start?": numbered starting points above the input box. Keys 1–9 pick one
 *  (only while you are not typing in a box, so the numbers stay free for your text). */
export function OptionCard({ title, options, onPick, onSkip }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (e.ctrlKey || e.metaKey || e.altKey || target.closest("input, textarea, select, [contenteditable]")) return;
      const n = Number(e.key);
      if (n >= 1 && n <= options.length) { e.preventDefault(); onPick(n - 1); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [options.length, onPick]);

  return (
    <div className="option-card" role="group" aria-label={title}>
      <p className="option-card-title">{title}</p>
      {options.map((o, i) => (
        <button key={o.title} type="button" className="option" onClick={() => onPick(i)}>
          <span className="option-text">{o.title}{o.hint && <span className="option-hint"> {o.hint}</span>}</span>
          <kbd className="option-key">{i + 1}</kbd>
        </button>
      ))}
      {onSkip && <button type="button" className="option option-skip" onClick={onSkip}>Skip</button>}
    </div>
  );
}
