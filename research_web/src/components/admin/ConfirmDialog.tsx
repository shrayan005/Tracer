import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

export type ConfirmAsk = {
  title: string;
  body: ReactNode;
  confirm: string;                    // the button's verb: "Lock account", "Disconnect"
  danger?: boolean;                   // a red button for actions that take something away
};

/** A confirm dialog for the admin panel's actions, as a hook: `const [dialog, ask] = useConfirm()`, render `dialog`,
 *  then `if (await ask({...})) ...`. Escape, Cancel and a click outside all answer false. */
export function useConfirm(): [ReactNode, (ask: ConfirmAsk) => Promise<boolean>] {
  const [open, setOpen] = useState<(ConfirmAsk & { resolve: (ok: boolean) => void }) | null>(null);
  const ask = useCallback((a: ConfirmAsk) => new Promise<boolean>((resolve) => setOpen({ ...a, resolve })), []);
  const close = useCallback((ok: boolean) => {
    setOpen((current) => {
      current?.resolve(ok);
      return null;
    });
  }, []);
  return [open && <ConfirmDialog {...open} onClose={close} />, ask];
}

function ConfirmDialog({ title, body, confirm, danger, onClose }: ConfirmAsk & { onClose: (ok: boolean) => void }) {
  const confirmButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    confirmButton.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(false); };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      before?.focus?.();                       // back to the button that opened it
    };
  }, [onClose]);                               // onClose is stable (useCallback with no deps): runs once

  return (
    <div className="admin-modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(false); }}>
      <div className="admin-modal" role="dialog" aria-modal="true" aria-labelledby="admin-modal-title">
        <h2 id="admin-modal-title">{title}</h2>
        <div className="admin-modal-body">{body}</div>
        <div className="admin-modal-actions">
          <button type="button" className="admin-btn" onClick={() => onClose(false)}>Cancel</button>
          <button ref={confirmButton} type="button" className={danger ? "admin-btn admin-btn-danger" : "admin-btn admin-btn-primary"}
                  onClick={() => onClose(true)}>
            {confirm}
          </button>
        </div>
      </div>
    </div>
  );
}
