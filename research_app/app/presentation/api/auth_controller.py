"""Login endpoints (step 7.3). The session token travels ONLY in an httpOnly cookie, never in a JSON body,
so the React app never touches it and an XSS bug can't read it.

Emailed codes (9 Dec 2026): with SMTP set up, /login and /register answer 202 + a CodeChallenge instead of a session;
/verify turns the challenge + the emailed code into the cookie, /resend sends a new code. /password/forgot and
/password/reset are the "Forgot password?" link. All the rules live in services/auth_service.py.

Log in with Google (9 Dec 2026): /google/start and /google/callback are full-page browser visits, not fetches:
they answer with redirects (to Google, then back into the web app). See services/google_login_service.py."""

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.common.logging import get_logger
from app.config import get_settings
from app.dependencies import get_auth_service, get_google_login_service, require_user_id
from app.domain.schemas import AuthProviders, CodeChallenge, Notice, UserInfo
from app.services.auth_service import MAX_PASSWORD, AuthService
from app.services.google_login_service import STATE_SECONDS, GoogleLoginFailed, GoogleLoginService

log = get_logger(__name__)

GOOGLE_STATE_COOKIE = "rpa_google_state"
GOOGLE_COOKIE_PATH = "/api/auth/google"          # the cookie goes only to the two Google endpoints

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Credentials(BaseModel):
    email: str = Field(max_length=320, examples=["you@example.com"])
    password: str = Field(max_length=MAX_PASSWORD)


class Registration(Credentials):
    display_name: str | None = Field(default=None, max_length=200)


def set_session_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        s.session_cookie_name, token, max_age=s.session_days * 86400,
        httponly=True,          # JavaScript can't read it
        secure=s.cookie_secure,  # HTTPS only in production
        samesite="lax",         # not sent on cross-site POSTs: blocks the classic CSRF attack
        path="/")


def client_ip(request: Request) -> str:
    """The caller's IP, for the per-IP login and sign-up limits. Behind a proxy (nginx, the Vite dev server)
    this is the PROXY's address unless uvicorn runs with --proxy-headers --forwarded-allow-ips=<proxy IP>
    and the proxy sends X-Forwarded-For: then uvicorn puts the real client IP here (see README). Never read
    X-Forwarded-For here directly: any client can send one."""
    return request.client.host if request.client else "unknown"


class CodeAnswer(BaseModel):
    challenge: str = Field(max_length=100)
    code: str = Field(max_length=12, examples=["123456"])


class ChallengeOnly(BaseModel):
    challenge: str = Field(max_length=100)


class ForgotPassword(BaseModel):
    email: str = Field(max_length=320)


class NewPassword(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=MAX_PASSWORD)


def logged_in_or_challenge(result: tuple[str, UserInfo] | CodeChallenge, response: Response,
                           done_status: int) -> UserInfo | CodeChallenge:
    """A session (cookie + the user, `done_status`), or step 2: 202 + the challenge, and no cookie yet."""
    if isinstance(result, CodeChallenge):
        response.status_code = status.HTTP_202_ACCEPTED
        return result
    token, user = result
    set_session_cookie(response, token)
    response.status_code = done_status
    return user


@router.post("/register", response_model=UserInfo | CodeChallenge, status_code=status.HTTP_201_CREATED,
             responses={202: {"model": CodeChallenge, "description": "a code was emailed: POST it to /verify"}})
async def register(body: Registration, request: Request, response: Response,
                   auth: AuthService = Depends(get_auth_service)) -> UserInfo | CodeChallenge:
    """Create an account. With email set up: 202 + a challenge (a code went to the address; the account exists only
    after /verify), the same for an address that already has an account. Without: 201, the account, logged in
    (409 if the email is taken). 403 if registration is closed, 429 after too many sign-ups from one IP."""
    result = await auth.start_signup(body.email, body.password, body.display_name, client_ip(request))
    return logged_in_or_challenge(result, response, status.HTTP_201_CREATED)


@router.post("/login", response_model=UserInfo | CodeChallenge,
             responses={202: {"model": CodeChallenge, "description": "a code was emailed: POST it to /verify"}})
async def login(body: Credentials, request: Request, response: Response,
                auth: AuthService = Depends(get_auth_service)) -> UserInfo | CodeChallenge:
    """200 + the session cookie, or (email set up) 202 + a challenge: the code went to the account's address.
    401 'wrong email or password' for every failure; 429 after too many; 503 if the email could not be sent."""
    result = await auth.start_login(body.email, body.password, client_ip(request))
    return logged_in_or_challenge(result, response, status.HTTP_200_OK)


@router.post("/verify", response_model=UserInfo)
async def verify(body: CodeAnswer, response: Response, auth: AuthService = Depends(get_auth_service)) -> UserInfo:
    """Step 2 of a login or sign-up: the emailed code -> the session cookie. 401 for a wrong code (with the tries
    left) or an expired one; after too many wrong codes the attempt ends and the login starts again."""
    token, user = await auth.verify_code(body.challenge, body.code)
    set_session_cookie(response, token)
    return user


@router.post("/resend", response_model=CodeChallenge)
async def resend(body: ChallengeOnly, auth: AuthService = Depends(get_auth_service)) -> CodeChallenge:
    """A new code for the same attempt (the old one stops working). 429 + Retry-After if asked too soon."""
    return await auth.resend_code(body.challenge)


@router.post("/password/forgot", response_model=Notice, status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(body: ForgotPassword, request: Request,
                          auth: AuthService = Depends(get_auth_service)) -> Notice:
    """Email a reset link. Always the same answer, whether or not the address has an account. 429 after too many
    requests from one IP; 503 if email isn't set up on this server."""
    await auth.forgot_password(body.email, client_ip(request))
    return Notice(detail="If an account uses that address, a link to reset its password is on its way.")


@router.post("/password/reset", response_model=Notice)
async def reset_password(body: NewPassword, request: Request,
                         auth: AuthService = Depends(get_auth_service)) -> Notice:
    """The link's token + a new password. Every session ends: log in again. 400 for a used or expired link."""
    await auth.reset_password(body.token, body.password, client_ip(request))
    return Notice(detail="Your password is changed. Log in with the new one.")


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, auth: AuthService = Depends(get_auth_service)) -> None:
    """End the session on the server AND remove the cookie (works even if already logged out)."""
    name = get_settings().session_cookie_name
    await auth.logout(request.cookies.get(name))
    response.delete_cookie(name, path="/")


@router.get("/me", response_model=UserInfo)
async def me(user_id: int = Depends(require_user_id), auth: AuthService = Depends(get_auth_service)) -> UserInfo:
    """Who is logged in (401 if nobody). The React app calls this on start."""
    return await auth.get_user(user_id)


@router.get("/providers", response_model=AuthProviders)
async def providers(google: GoogleLoginService = Depends(get_google_login_service),
                    auth: AuthService = Depends(get_auth_service)) -> AuthProviders:
    """What the login page may offer (no login needed): the Google button, and sign-up."""
    return AuthProviders(google=google.enabled, registration_open=get_settings().registration_open,
                         password_reset=auth.password_reset)


@router.get("/google/start", response_class=RedirectResponse, status_code=status.HTTP_302_FOUND)
async def google_start(next_path: str | None = Query(None, alias="next", max_length=500),
                       google: GoogleLoginService = Depends(get_google_login_service)) -> RedirectResponse:
    """Send the browser to Google's account picker. `next`: the web app page to open after the login."""
    try:
        url, state = await google.start(next_path)
    except GoogleLoginFailed as e:
        return login_page_with_error(e.code)
    response = RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(GOOGLE_STATE_COOKIE, state, max_age=STATE_SECONDS, httponly=True,
                        secure=get_settings().cookie_secure,
                        samesite="lax",          # lax: still sent when Google sends the browser back (a top-level GET)
                        path=GOOGLE_COOKIE_PATH)
    return response


@router.get("/google/callback", response_class=RedirectResponse, status_code=status.HTTP_302_FOUND)
async def google_callback(request: Request, code: str | None = Query(None, max_length=2000),
                          state: str | None = Query(None, max_length=200),
                          error: str | None = Query(None, max_length=200),
                          google: GoogleLoginService = Depends(get_google_login_service)) -> RedirectResponse:
    """Google sends the browser here. Logged in -> the session cookie + the page from `next`; else the login page
    with ?error=<code>."""
    try:
        login = await google.finish(code=code, state=state, cookie_state=request.cookies.get(GOOGLE_STATE_COOKIE),
                                    error=error, client_ip=client_ip(request))
    except GoogleLoginFailed as e:
        log.info("google login failed: %s", e.code)
        response = login_page_with_error(e.code)
    else:
        response = RedirectResponse(login.next_path, status_code=status.HTTP_302_FOUND)
        set_session_cookie(response, login.token)
    response.delete_cookie(GOOGLE_STATE_COOKIE, path=GOOGLE_COOKIE_PATH)
    response.headers["Cache-Control"] = "no-store"
    return response


def login_page_with_error(code: str) -> RedirectResponse:
    return RedirectResponse("/login?" + urlencode({"error": code}), status_code=status.HTTP_302_FOUND)
