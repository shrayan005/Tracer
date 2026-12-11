import { AlertCircle, Eye, EyeOff, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Logo } from "./Logo";
import "../styles/auth.css";

/** The page around every login, sign-up and password form: the brand, the card, and the specimen on the right. */
export function AuthFrame({ children, foot = "Your topics, papers and chats are visible to your account only." }: {
  children: React.ReactNode;
  foot?: string;                     // the line at the bottom (the admin login says what admin accounts are)
}) {
  return (
    <div className="auth">
      <main className="auth-main">
        <Link to="/" className="auth-brand" aria-label="Tracer home"><Logo size={22} /></Link>
        <div className="auth-center">
          <div className="auth-card">{children}</div>
        </div>
        <p className="auth-foot">{foot}</p>
      </main>
      <aside className="auth-aside" aria-hidden="true">
        <TraceSpecimen />
      </aside>
    </div>
  );
}

export function AuthAlert({ text }: { text: string | null | undefined }) {
  return text ? <p className="auth-alert" role="alert"><AlertCircle size={15} />{text}</p> : null;
}

/** A password box with a show/hide button. `hint` (sign-up and reset) shows under it. */
export function PasswordField({ id, label = "Password", value, onChange, autoComplete, minLength, hint, autoFocus }: {
  id: string;
  label?: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: "new-password" | "current-password";
  minLength?: number;
  hint?: { ok: boolean; text: string };
  autoFocus?: boolean;
}) {
  const [show, setShow] = useState(false);
  const hintId = `${id}-hint`;
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="auth-pw">
        <input id={id} className="input" type={show ? "text" : "password"} required minLength={minLength} maxLength={128}
               autoComplete={autoComplete} autoFocus={autoFocus} aria-describedby={hint ? hintId : undefined}
               value={value} onChange={(e) => onChange(e.target.value)} />
        <button type="button" className="auth-pw-toggle" onClick={() => setShow(!show)}
                aria-label={show ? "Hide password" : "Show password"} aria-pressed={show}>
          {show ? <EyeOff size={16} /> : <Eye size={16} />}
        </button>
      </div>
      {hint && <small id={hintId} className={hint.ok ? "auth-hint ok" : "auth-hint"}>{hint.text}</small>}
    </div>
  );
}

/** What Tracer does, in one picture: a sentence, the passage behind it, and the code's check. */
function TraceSpecimen() {
  return (
    <figure className="auth-specimen">
      <p className="auth-specimen-label">Every sentence, traced</p>
      <p className="auth-claim">
        Creatine with resistance training showed no clear additional benefit for muscle mass<sup>1</sup>.
      </p>
      <div className="auth-thread" />
      <div className="auth-passage">
        <div className="auth-passage-meta"><span className="auth-num">1</span> Yao et al., 2026 · discussion</div>
        <p>… <mark>No clear additional benefits were observed for muscle mass or physical function.</mark> …</p>
      </div>
      <figcaption className="auth-check"><ShieldCheck size={14} /> Quote found in the paper</figcaption>
    </figure>
  );
}
