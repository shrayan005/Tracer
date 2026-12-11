"""
The OAuth login + "Allow?" page (3 Dec 2026): where /authorize sends the browser (TracerOAuthProvider.authorize).
Plain server-made HTML, no React: it must work even when the web UI isn't running, and has no JavaScript at all.

    GET  /oauth/consent?request=...   logged in (the web app's session cookie) -> "Allow <app>?"; else a login form
    POST /oauth/login                 email + password -> the same session cookie as the web app -> back to the page
                                      (with email set up: first a "check your email" code form -> POST /oauth/verify)
    POST /oauth/consent               Allow / Deny -> 303 to the app's redirect_uri (with a code, or an error)

Protections:
    CSRF          the Allow form carries HMAC(session token, request id). Another site can't compute it (it can't
                  read the httpOnly cookie), so it can't make a logged-in user's browser "click" Allow for the
                  attacker's request. The cookie is also SameSite=Lax (not sent on cross-site POSTs).
    clickjacking  frame-ancestors 'none' + X-Frame-Options DENY: no other page can show this one in an invisible
                  frame over a fake button.
    honesty       the page names the app (its name is SELF-DECLARED at registration, so it says so) and where
                  the browser goes afterwards; html.escape on everything that came from a client.
    login limits  the same AuthService.login as the web app: per-email and per-IP lockouts apply.
"""

import hashlib
import hmac
from html import escape
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import get_settings
from app.dependencies import get_auth_service, get_oauth_provider
from app.domain.errors import (AuthError, EmailError, ForbiddenError, NotFoundError, TooManyAttemptsError,
                               WrongCodeError)
from app.domain.schemas import CodeChallenge
from app.presentation.api.auth_controller import client_ip, set_session_cookie
from app.services.auth_service import AuthService
from app.services.oauth_provider import PendingAuthorization, TracerOAuthProvider

router = APIRouter(prefix="/oauth", include_in_schema=False)

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",          # the request id in the URL never leaks to another site
}

STYLE = """
body{font:16px/1.5 system-ui,sans-serif;background:#f6f7f9;color:#1d2330;margin:0;padding:16px}
main{max-width:420px;margin:8vh auto;background:#fff;border:1px solid #e3e6eb;border-radius:12px;padding:28px}
h1{font-size:20px;margin:0 0 12px}p{margin:8px 0}.muted{color:#5b6475;font-size:14px}
ul{padding-left:20px;margin:8px 0}label{display:block;margin:12px 0 4px;font-size:14px}
input{width:100%;box-sizing:border-box;padding:10px;border:1px solid #c9ced8;border-radius:8px;font:inherit}
.row{display:flex;gap:8px;margin-top:20px}button{flex:1;padding:10px;border-radius:8px;font:inherit;cursor:pointer;
border:1px solid #c9ced8;background:#fff}button.primary{background:#2f5bea;border-color:#2f5bea;color:#fff}
.error{background:#fdecec;color:#9b1c1c;padding:8px 10px;border-radius:8px;font-size:14px}
code{background:#f0f2f5;padding:1px 4px;border-radius:4px}
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    html = (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{escape(title)} · Tracer</title>"
            f"<style>{STYLE}</style></head><body><main>{body}</main></body></html>")
    return HTMLResponse(html, status_code=status, headers=HEADERS)


def consent_csrf(session_token: str, request_id: str) -> str:
    return hmac.new(session_token.encode(), request_id.encode(), hashlib.sha256).hexdigest()


def app_name(p: PendingAuthorization) -> str:
    return escape(p.client_name) if p.client_name else "An app with no name"


def expired() -> HTMLResponse:
    return page("Link expired", "<h1>This sign-in link has expired</h1><p>It was already used, or it is older than "
                "10 minutes. Go back to your app and connect again.</p>", status=400)


def login_form(p: PendingAuthorization, error: str | None = None) -> HTMLResponse:
    err = f"<p class=error>{escape(error)}</p>" if error else ""
    return page("Log in", f"""
<h1>Log in to Tracer</h1>
<p class=muted><b>{app_name(p)}</b> wants to use your Tracer account. Log in first.</p>{err}
<form method=post action="/oauth/login">
  <input type=hidden name=request value="{escape(p.request_id)}">
  <label for=email>Email</label><input id=email name=email type=email autocomplete=username required>
  <label for=password>Password</label>
  <input id=password name=password type=password autocomplete=current-password required>
  <div class=row><button class=primary type=submit>Log in</button></div>
</form>""", status=401 if error else 200)


def consent_form(p: PendingAuthorization, email: str, csrf: str) -> HTMLResponse:
    back_to = urlparse(p.redirect_uri)
    return page("Allow access?", f"""
<h1>Allow <b>{app_name(p)}</b> to use Tracer?</h1>
<p>It will act as <b>{escape(email)}</b> and can:</p>
<ul><li>see your topics, reports and paper passages</li>
<li>ask questions and start research (this uses your daily LLM budget)</li></ul>
<p class=muted>Only allow it if you just started this from that app: its name is chosen by the app itself.
After you choose, your browser goes back to <code>{escape(f"{back_to.scheme}://{back_to.netloc}")}</code>.
You can disconnect it any time in Tracer: <b>Workspace menu → Connected apps</b>.</p>
<form method=post action="/oauth/consent">
  <input type=hidden name=request value="{escape(p.request_id)}">
  <input type=hidden name=csrf value="{csrf}">
  <div class=row><button type=submit name=decision value=deny>Deny</button>
  <button class=primary type=submit name=decision value=allow>Allow</button></div>
</form>""")


async def logged_in(request: Request, auth: AuthService) -> tuple[str, int, str] | None:
    """(session token, user id, email) from the web app's cookie, or None."""
    token = request.cookies.get(get_settings().session_cookie_name)
    user_id = await auth.user_id_for(token)
    if user_id is None:
        return None
    try:
        user = await auth.get_user(user_id)
    except AuthError:                                    # locked or deleted since the login
        return None
    return token, user_id, user.email


@router.get("/consent")
async def consent(request: Request, request_id: str = Query("", alias="request", max_length=100),
                  auth: AuthService = Depends(get_auth_service),
                  oauth: TracerOAuthProvider = Depends(get_oauth_provider)) -> HTMLResponse:
    pending = await oauth.pending(request_id)
    if pending is None:
        return expired()
    who = await logged_in(request, auth)
    if who is None:
        return login_form(pending)
    token, _, email = who
    return consent_form(pending, email, consent_csrf(token, request_id))


def not_cross_site(request: Request) -> None:
    """These pages are plain HTML forms that log the browser in. A form on another site could post the
    ATTACKER's email + password here and log the victim's browser in as the attacker (login CSRF): the victim's
    research then lands in the attacker's account. Browsers say where a request came from in Sec-Fetch-Site;
    a cross-site post is refused. (The JSON login is safe already: a cross-site form can't send JSON.)"""
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise ForbiddenError("this form only works from this site's own pages")


@router.post("/login", dependencies=[Depends(not_cross_site)])
async def login(request: Request, request_id: str = Form(..., alias="request", max_length=100),
                email: str = Form(..., max_length=320), password: str = Form(..., max_length=128),
                auth: AuthService = Depends(get_auth_service),
                oauth: TracerOAuthProvider = Depends(get_oauth_provider)):
    pending = await oauth.pending(request_id)
    if pending is None:
        return expired()
    try:
        result = await auth.start_login(email, password, client_ip(request))
    except (AuthError, TooManyAttemptsError, EmailError) as e:
        return login_form(pending, str(e))
    if isinstance(result, CodeChallenge):                # the emailed code first, as on the web login page
        return code_form(pending, result)
    token, _ = result
    return to_consent(request_id, token)


@router.post("/verify", dependencies=[Depends(not_cross_site)])
async def verify(request_id: str = Form(..., alias="request", max_length=100),
                 challenge: str = Form(..., max_length=100), code: str = Form(..., max_length=12),
                 action: str = Form("verify", pattern="^(verify|resend)$"),
                 auth: AuthService = Depends(get_auth_service),
                 oauth: TracerOAuthProvider = Depends(get_oauth_provider)):
    """The emailed code (or "send a new code") for the login above."""
    pending = await oauth.pending(request_id)
    if pending is None:
        return expired()
    try:
        if action == "resend":
            return code_form(pending, await auth.resend_code(challenge), notice="A new code is on its way.")
        token, _ = await auth.verify_code(challenge, code)
    except (WrongCodeError, TooManyAttemptsError, EmailError) as e:      # tries left / too soon: the same form
        return code_form(pending, None, error=str(e), challenge=challenge)
    except AuthError as e:                               # expired or used up: back to the password
        return login_form(pending, str(e))
    return to_consent(request_id, token)


def to_consent(request_id: str, token: str) -> RedirectResponse:
    response = RedirectResponse(f"/oauth/consent?request={request_id}", status_code=303)
    set_session_cookie(response, token)                  # also logs the browser in to the web app
    return response


def code_form(p: PendingAuthorization, sent: CodeChallenge | None, error: str | None = None,
              notice: str | None = None, challenge: str | None = None) -> HTMLResponse:
    challenge = sent.challenge if sent is not None else challenge or ""
    where = f" to <b>{escape(sent.email_hint)}</b>" if sent is not None else ""
    err = f"<p class=error>{escape(error)}</p>" if error else ""
    note = f"<p class=muted>{escape(notice)}</p>" if notice else ""
    return page("Enter the code", f"""
<h1>Check your email</h1>
<p class=muted>We sent a 6-digit code{where}. Enter it to finish logging in.</p>{err}{note}
<form method=post action="/oauth/verify">
  <input type=hidden name=request value="{escape(p.request_id)}">
  <input type=hidden name=challenge value="{escape(challenge)}">
  <label for=code>Code</label>
  <input id=code name=code inputmode=numeric autocomplete=one-time-code pattern="[0-9 ]*" maxlength=12 autofocus>
  <div class=row><button type=submit name=action value=resend formnovalidate>Send a new code</button>
  <button class=primary type=submit name=action value=verify>Continue</button></div>
</form>""", status=401 if error else 200)


@router.post("/consent")
async def decide(request: Request, request_id: str = Form(..., alias="request", max_length=100),
                 csrf: str = Form(..., max_length=100), decision: str = Form(..., pattern="^(allow|deny)$"),
                 auth: AuthService = Depends(get_auth_service),
                 oauth: TracerOAuthProvider = Depends(get_oauth_provider)):
    who = await logged_in(request, auth)
    if who is None:                                      # logged out meanwhile: show the login form again
        return RedirectResponse(f"/oauth/consent?request={request_id}", status_code=303)
    token, user_id, _ = who
    if not hmac.compare_digest(csrf, consent_csrf(token, request_id)):
        return page("Refused", "<h1>This form didn't come from Tracer's page</h1><p>Nothing was allowed. "
                    "Go back to your app and connect again.</p>", status=403)
    try:
        url = await oauth.approve(request_id, user_id) if decision == "allow" else await oauth.deny(request_id)
    except NotFoundError:
        return expired()
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
