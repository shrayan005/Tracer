import { AlertCircle, Eye, EyeOff, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useAuthProviders, useLogin, useMe, useRegister } from "../api/queries";
import { Logo } from "../components/Logo";
import { googleStartUrl, loginErrorMessage, MIN_PASSWORD, passwordHint, safeNext } from "../lib/auth";
import "../styles/auth.css";

type Mode = "login" | "signup";

/** /login and /signup (9 Dec 2026): Google, or email + password. After either, back to the page that sent the
 *  person here (AppLayout's `from`, or ?next=). Google errors come back as /login?error=<code>. */
export function AuthPage({ mode }: { mode: Mode }) {
  const location = useLocation();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const from = safeNext((location.state as { from?: string } | null)?.from ?? params.get("next"));
  const me = useMe();
  const providers = useAuthProviders();
  const login = useLogin();
  const register = useRegister();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  if (me.data) return <Navigate to={from} replace />; // already logged in

  const signup = mode === "signup";
  const action = signup ? register : login;
  const closed = signup && providers.data?.registration_open === false;
  const google = providers.data?.google === true;
  const error = action.error?.message ?? loginErrorMessage(params.get("error"));
  const hint = passwordHint(password);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const done = { onSuccess: () => navigate(from, { replace: true }) };
    if (signup) register.mutate({ email, password, display_name: name.trim() || undefined }, done);
    else login.mutate({ email, password }, done);
  };

  return (
    <div className="auth">
      <main className="auth-main">
        <Link to="/" className="auth-brand" aria-label="Tracer home"><Logo size={22} /></Link>

        <div className="auth-center">
          <div className="auth-card">
            <h1>{signup ? "Create your account" : "Log in to Tracer"}</h1>
            <p className="auth-sub">
              {signup ? "Research where every claim traces back to its passage." : "Welcome back. Your topics are where you left them."}
            </p>

            {error && <p className="auth-alert" role="alert"><AlertCircle size={15} />{error}</p>}

            {closed ? (
              <p className="auth-notice">Sign-up is closed on this server. Ask the admin for an account.</p>
            ) : (
              <>
                {google && (
                  <>
                    <a className="auth-google" href={googleStartUrl(from)}>
                      <GoogleMark /> {signup ? "Sign up with Google" : "Continue with Google"}
                    </a>
                    <div className="auth-or"><span>or with email</span></div>
                  </>
                )}

                <form onSubmit={submit}>
                  {signup && (
                    <label className="field">
                      <span>Name <em>(optional)</em></span>
                      <input className="input" autoComplete="name" maxLength={200} value={name}
                             onChange={(e) => setName(e.target.value)} />
                    </label>
                  )}
                  <label className="field">
                    <span>Email</span>
                    <input className="input" type="email" autoComplete="email" required autoFocus={!google}
                           maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
                  </label>
                  <div className="field">
                    <label htmlFor="auth-password">Password</label>
                    <div className="auth-pw">
                      <input id="auth-password" className="input" type={showPassword ? "text" : "password"} required
                             minLength={signup ? MIN_PASSWORD : undefined} maxLength={128}
                             autoComplete={signup ? "new-password" : "current-password"}
                             aria-describedby={signup ? "password-hint" : undefined}
                             value={password} onChange={(e) => setPassword(e.target.value)} />
                      <button type="button" className="auth-pw-toggle" onClick={() => setShowPassword(!showPassword)}
                              aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword}>
                        {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                      </button>
                    </div>
                    {signup && <small id="password-hint" className={hint.ok ? "auth-hint ok" : "auth-hint"}>{hint.text}</small>}
                  </div>
                  <button className="button auth-submit" disabled={action.isPending}>
                    {action.isPending ? (signup ? "Creating account…" : "Logging in…") : signup ? "Create account" : "Log in"}
                  </button>
                </form>
              </>
            )}

            <p className="auth-switch">
              {signup ? "Already have an account? " : "New to Tracer? "}
              <Link to={signup ? "/login" : "/signup"} state={{ from }}>{signup ? "Log in" : "Create an account"}</Link>
            </p>
          </div>
        </div>

        <p className="auth-foot">Your topics, papers and chats are visible to your account only.</p>
      </main>

      <aside className="auth-aside" aria-hidden="true">
        <TraceSpecimen />
      </aside>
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

/** Google's "G", as its sign-in button guidelines ask. */
function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  );
}
