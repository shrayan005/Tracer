// Small pieces every admin page uses: the page header, cards, stat tiles, meters, status pills, empty states.
import { AlertTriangle, CheckCircle2, Clock, Loader2, Lock, XCircle, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

/** The top of every admin page: title, one line under it, actions on the right. */
export function AdminHeader({ title, sub, actions, back }: {
  title: ReactNode; sub?: ReactNode; actions?: ReactNode; back?: ReactNode;
}) {
  return (
    <header className="admin-header">
      {back && <div className="admin-back">{back}</div>}
      <div className="admin-header-row">
        <div className="admin-header-text">
          <h1>{title}</h1>
          {sub && <p>{sub}</p>}
        </div>
        {actions && <div className="admin-header-actions">{actions}</div>}
      </div>
    </header>
  );
}

/** A white card with a title row (optional action on the right). */
export function Card({ title, action, children, className = "" }: {
  title?: ReactNode; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`admin-card ${className}`}>
      {(title || action) && (
        <div className="admin-card-head">
          {title && <h2>{title}</h2>}
          {action && <div className="admin-card-action">{action}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

/** A headline number: label, value, and an optional line under it. */
export function StatTile({ label, value, note, tone }: {
  label: string; value: ReactNode; note?: ReactNode; tone?: "danger" | "warn";
}) {
  return (
    <div className="admin-stat">
      <div className="admin-stat-label">{label}</div>
      <div className="admin-stat-value">{value}</div>
      {note && <div className={tone ? `admin-stat-note ${tone}` : "admin-stat-note"}>{note}</div>}
    </div>
  );
}

/** A ratio against a limit: the track is a lighter step of the fill's own hue; warning at 80%, danger at 100%. */
export function Meter({ share, level, label }: { share: number; level: "" | "high" | "full"; label: string }) {
  const percent = Math.round(share * 100);
  return (
    <div className="admin-meter" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100}
         aria-valuenow={percent}>
      <span className={level ? `admin-meter-fill ${level}` : "admin-meter-fill"} style={{ width: `${share * 100}%` }} />
    </div>
  );
}

export type PillTone = "ok" | "warn" | "danger" | "info" | "neutral";

/** A state, always as icon + word (never colour alone). */
export function Pill({ tone, icon: Icon, children, spin = false }: {
  tone: PillTone; icon?: LucideIcon; children: ReactNode; spin?: boolean;
}) {
  return (
    <span className={`admin-pill admin-pill-${tone}`}>
      {Icon && <Icon size={12} className={spin ? "spin" : undefined} aria-hidden="true" />}
      {children}
    </span>
  );
}

const JOB_STATES: Record<string, [PillTone, LucideIcon, string]> = {
  done: ["ok", CheckCircle2, "Done"],
  failed: ["danger", XCircle, "Failed"],
  running: ["info", Loader2, "Running"],
  queued: ["neutral", Clock, "Queued"],
};

export function JobStatus({ status }: { status: string }) {
  const [tone, icon, label] = JOB_STATES[status] ?? ["neutral", Clock, status];
  return <Pill tone={tone} icon={icon} spin={status === "running"}>{label}</Pill>;
}

export function AccountStatus({ active }: { active: boolean }) {
  return active ? <Pill tone="ok" icon={CheckCircle2}>Active</Pill> : <Pill tone="danger" icon={Lock}>Locked</Pill>;
}

export function ProviderState({ state }: { state: string }) {
  return state === "ok" ? <Pill tone="ok" icon={CheckCircle2}>Working</Pill>
    : <Pill tone="warn" icon={AlertTriangle}>Blocked</Pill>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="admin-empty">
      <strong>{title}</strong>
      {children && <span>{children}</span>}
    </div>
  );
}

/** Loading rows that keep the card's shape. */
export function LoadingRows({ rows = 4 }: { rows?: number }) {
  return (
    <div className="admin-loading-rows" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <div key={i} className="admin-loading-row" />)}
    </div>
  );
}
