import { useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { useAdminLogin, useAdminMe } from "../../api/queries";
import { AuthAlert, AuthFrame, PasswordField } from "../../components/AuthFrame";
import { safeAdminNext } from "../../lib/admin";
import "../../styles/admin.css";

/** The admin panel's own login, in the same frame as the research login: admin accounts only (made on the server).
 *  A research account can't sign in here, and this login gives no access to the research app. */
export function AdminLoginPage() {
  const me = useAdminMe();
  const login = useAdminLogin();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeAdminNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  if (me.data) return <Navigate to={next} replace />;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    login.mutate({ email, password }, { onSuccess: () => navigate(next, { replace: true }) });
  };

  return (
    <AuthFrame foot="Admin accounts are made on the server. An admin session ends after an hour without use.">
      <h1>Admin sign in</h1>
      <p className="auth-sub">For Tracer's administrators. Research accounts don't sign in here.</p>

      {params.get("expired") && !login.error && (
        <p className="auth-notice admin-auth-notice" role="status">Your admin session ended. Sign in again to continue.</p>
      )}
      <AuthAlert text={login.error?.message} />

      <form onSubmit={submit}>
        <div className="field">
          <label htmlFor="admin-email">Admin email</label>
          <input id="admin-email" className="input" type="email" autoComplete="username" required maxLength={320}
                 autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <PasswordField id="admin-password" value={password} onChange={setPassword} autoComplete="current-password" />
        <button className="button auth-submit" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </button>
      </form>

      <p className="auth-switch">Not an admin? <Link to="/login">Sign in to Tracer</Link></p>
    </AuthFrame>
  );
}
