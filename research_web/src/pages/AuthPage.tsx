import { useEffect, useState } from "react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useAuthProviders, useLogin, useMe, useRegister, useResendCode, useVerifyCode } from "../api/queries";
import type { CodeChallenge } from "../api/types";
import { AuthAlert, AuthFrame, PasswordField } from "../components/AuthFrame";
import { CODE_LENGTH, cleanCode, googleStartUrl, isChallenge, loginErrorMessage, MIN_PASSWORD, passwordHint, resendLabel,
  safeNext } from "../lib/auth";

type Mode = "login" | "signup";

/** /login and /signup (9 Dec 2026): Google, or email + password. After either, back to the page that sent the
 *  person here (AppLayout's `from`, or ?next=). Google errors come back as /login?error=<code>.
 *  When the server sends email codes, the password step answers with a challenge and a code step follows. */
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
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);

  if (me.data) return <Navigate to={from} replace />; // already logged in

  if (challenge) {
    return (
      <AuthFrame>
        <CodeStep challenge={challenge} onResent={setChallenge} onDone={() => navigate(from, { replace: true })}
                  onBack={() => { setChallenge(null); setPassword(""); login.reset(); register.reset(); }} />
      </AuthFrame>
    );
  }

  const signup = mode === "signup";
  const action = signup ? register : login;
  const closed = signup && providers.data?.registration_open === false;
  const google = providers.data?.google === true;
  const error = action.error?.message ?? loginErrorMessage(params.get("error"));

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const done = {
      onSuccess: (result: Parameters<typeof isChallenge>[0]) => {
        if (isChallenge(result)) setChallenge(result);
        else navigate(from, { replace: true });
      },
    };
    if (signup) register.mutate({ email, password, display_name: name.trim() || undefined }, done);
    else login.mutate({ email, password }, done);
  };

  return (
    <AuthFrame>
      <h1>{signup ? "Create your account" : "Log in to Tracer"}</h1>
      <p className="auth-sub">
        {signup ? "Research where every claim traces back to its passage." : "Welcome back. Your topics are where you left them."}
      </p>

      <AuthAlert text={error} />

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
            <PasswordField id="auth-password" value={password} onChange={setPassword}
                           autoComplete={signup ? "new-password" : "current-password"}
                           minLength={signup ? MIN_PASSWORD : undefined}
                           hint={signup ? passwordHint(password) : undefined} />
            {!signup && providers.data?.password_reset && (
              <p className="auth-forgot"><Link to="/forgot-password" state={{ email }}>Forgot password?</Link></p>
            )}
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
    </AuthFrame>
  );
}

/** Step 2: the 6-digit code from the email. A new code can be asked for after `resend_after` seconds. */
function CodeStep({ challenge, onResent, onDone, onBack }: {
  challenge: CodeChallenge;
  onResent: (next: CodeChallenge) => void;
  onDone: () => void;
  onBack: () => void;
}) {
  const verify = useVerifyCode();
  const resend = useResendCode();
  const [code, setCode] = useState("");
  const [wait, setWait] = useState(challenge.resend_after);
  const [sent, setSent] = useState(false);

  useEffect(() => {
    const timer = window.setInterval(() => setWait((left) => (left > 0 ? left - 1 : left)), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const signup = challenge.purpose === "signup";
  const error = verify.error?.message ?? resend.error?.message;

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    verify.mutate({ challenge: challenge.challenge, code }, { onSuccess: onDone });
  };
  const again = () => {
    verify.reset();
    resend.mutate(challenge.challenge, {
      onSuccess: (next) => { setCode(""); setSent(true); setWait(next.resend_after); onResent(next); },
    });
  };

  return (
    <>
      <h1>Check your email</h1>
      <p className="auth-sub">
        We sent a {CODE_LENGTH}-digit code to <strong>{challenge.email_hint}</strong>.
        {signup ? " Enter it to create your account." : " Enter it to finish logging in."}
        {" "}It works for {Math.round(challenge.expires_in / 60)} minutes.
      </p>

      <AuthAlert text={error} />
      {sent && !error && <p className="auth-notice" role="status">A new code is on its way.</p>}

      <form onSubmit={submit}>
        <label className="field">
          <span>Code</span>
          <input className="input auth-code" inputMode="numeric" autoComplete="one-time-code" required autoFocus
                 pattern={`\\d{${CODE_LENGTH}}`} maxLength={CODE_LENGTH + 4} value={code}
                 onChange={(e) => setCode(cleanCode(e.target.value))} />
        </label>
        <button className="button auth-submit" disabled={verify.isPending || code.length !== CODE_LENGTH}>
          {verify.isPending ? "Checking…" : signup ? "Create account" : "Log in"}
        </button>
      </form>

      <p className="auth-switch auth-code-actions">
        <button type="button" className="auth-link" onClick={again} disabled={wait > 0 || resend.isPending}>
          {resend.isPending ? "Sending…" : resendLabel(wait)}
        </button>
        <button type="button" className="auth-link" onClick={onBack}>
          {signup ? "Use another address" : "Use another account"}
        </button>
      </p>
    </>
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
