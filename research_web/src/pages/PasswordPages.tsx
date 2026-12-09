import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useForgotPassword, useResetPassword } from "../api/queries";
import { AuthAlert, AuthFrame, PasswordField } from "../components/AuthFrame";
import { MIN_PASSWORD, passwordHint } from "../lib/auth";

/** /forgot-password: ask for a reset link. The answer is the same whether or not the address has an account. */
export function ForgotPasswordPage() {
  const location = useLocation();
  const forgot = useForgotPassword();
  const [email, setEmail] = useState((location.state as { email?: string } | null)?.email ?? "");

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    forgot.mutate(email.trim());
  };

  return (
    <AuthFrame>
      <h1>Reset your password</h1>
      {forgot.data ? (
        <>
          <p className="auth-notice" role="status">{forgot.data.detail}</p>
          <p className="auth-sub">The link works once and only for a short while. Check the spam folder if it is not there
            in a few minutes.</p>
        </>
      ) : (
        <>
          <p className="auth-sub">Enter the email you log in with. We will send a link to choose a new password.</p>
          <AuthAlert text={forgot.error?.message} />
          <form onSubmit={submit}>
            <label className="field">
              <span>Email</span>
              <input className="input" type="email" autoComplete="email" required autoFocus maxLength={320}
                     value={email} onChange={(e) => setEmail(e.target.value)} />
            </label>
            <button className="button auth-submit" disabled={forgot.isPending}>
              {forgot.isPending ? "Sending…" : "Send the link"}
            </button>
          </form>
        </>
      )}
      <p className="auth-switch">Remembered it? <Link to="/login">Log in</Link></p>
    </AuthFrame>
  );
}

/** /reset-password?token=...: the page the emailed link opens. The token leaves the address bar at once (kept in
 *  the router state), so it is not in the history or sent as a Referer. */
export function ResetPasswordPage() {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const reset = useResetPassword();
  const [token] = useState(params.get("token") ?? (location.state as { token?: string } | null)?.token ?? "");
  const [password, setPassword] = useState("");

  useEffect(() => {
    if (params.has("token")) navigate("/reset-password", { replace: true, state: { token } });
  }, [params, navigate, token]);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    reset.mutate({ token, password });
  };

  if (!token) {
    return (
      <AuthFrame>
        <h1>Choose a new password</h1>
        <AuthAlert text="This page needs the link from the email. Ask for a new one if it has expired." />
        <p className="auth-switch"><Link to="/forgot-password">Send a new link</Link></p>
      </AuthFrame>
    );
  }

  return (
    <AuthFrame>
      <h1>Choose a new password</h1>
      {reset.data ? (
        <>
          <p className="auth-notice" role="status">{reset.data.detail}</p>
          <p className="auth-sub">Every device that was logged in has been logged out.</p>
          <Link className="button auth-submit" to="/login">Log in</Link>
        </>
      ) : (
        <>
          <AuthAlert text={reset.error?.message} />
          <form onSubmit={submit}>
            <PasswordField id="new-password" label="New password" value={password} onChange={setPassword}
                           autoComplete="new-password" minLength={MIN_PASSWORD} hint={passwordHint(password)} autoFocus />
            <button className="button auth-submit" disabled={reset.isPending}>
              {reset.isPending ? "Saving…" : "Save the new password"}
            </button>
          </form>
          {reset.error && <p className="auth-switch"><Link to="/forgot-password">Send a new link</Link></p>}
        </>
      )}
    </AuthFrame>
  );
}
