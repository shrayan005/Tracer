import { Check, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

export type MenuItem =
  | { label: React.ReactNode; onSelect: () => void; icon?: LucideIcon; hint?: string; active?: boolean; danger?: boolean }
  | { heading: string }
  | "divider";

type Props = {
  items: MenuItem[];
  children: React.ReactNode;          // what the trigger button shows
  className?: string;                 // the trigger button's class
  title?: string;
  align?: "left" | "right";
  up?: boolean;                       // open above the trigger (for things at the bottom of the screen)
  stacked?: boolean;                  // hint goes under the label and may wrap (for longer descriptions)
};

/** A button that opens a small list of actions (the "⌄" and "⋯" menus). Closes on a pick, a click outside or Esc. */
export function Menu({ items, children, className = "menu-trigger", title, align = "left", up = false, stacked = false }: Props) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("mousedown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);

  return (
    <div className="menu" ref={root}>
      <button type="button" className={className} title={title} aria-label={title} aria-haspopup="menu"
              aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {children}
      </button>
      {open && (
        <div className={`menu-pop menu-${align}${up ? " menu-up" : ""}${stacked ? " menu-stacked" : ""}`} role="menu">
          {items.map((item, i) => {
            if (item === "divider") return <hr key={i} className="menu-divider" />;
            if ("heading" in item) return <div key={i} className="menu-heading">{item.heading}</div>;
            const Icon = item.icon;
            return (
              <button key={i} type="button" role="menuitem"
                      className={`menu-item${item.danger ? " danger" : ""}${item.active ? " active" : ""}`}
                      onClick={() => { setOpen(false); item.onSelect(); }}>
                {Icon && <Icon size={15} />}
                {stacked ? (
                  <span className="menu-text">
                    <span className="menu-label">{item.label}</span>
                    {item.hint && <span className="menu-hint">{item.hint}</span>}
                  </span>
                ) : (
                  <>
                    <span className="menu-label">{item.label}</span>
                    {item.hint && <span className="menu-hint">{item.hint}</span>}
                  </>
                )}
                {item.active && <Check size={14} className="menu-check" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
