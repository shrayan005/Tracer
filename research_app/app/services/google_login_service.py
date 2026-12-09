"""
Log in with Google, end to end (9 Dec 2026). The browser makes two requests to us:

    start      GET /api/auth/google/start?next=/app/topics/3
               -> a random `state`, a PKCE verifier and a `nonce`, kept in Redis for 10 minutes under the state's
                  hash; the state also goes into a short httpOnly cookie in THIS browser; then off to Google.
    callback   GET /api/auth/google/callback?code=...&state=...
               -> the state must match the cookie AND be in Redis (used once: deleted on the first try). That
                  stops "login CSRF": an attacker can't make your browser finish a login THEY started, because
                  your browser lacks their cookie. Then the code is swapped for Google's ID token, and
                  AuthService.login_with_google gives a normal session, exactly like a password login.

Every failure becomes a short code (GoogleLoginFailed.code) that the login page turns into a sentence; the page
never shows text taken from the URL, so a crafted link can't put words on our login page.
"""

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass

from app.common.logging import get_logger
from app.domain.errors import AuthError, ConflictError, ForbiddenError, InvalidInputError, TooManyAttemptsError
from app.domain.schemas import UserInfo
from app.integrations.google_oauth import GoogleOAuthClient, GoogleOAuthError
from app.services.auth_service import AuthService

log = get_logger(__name__)

STATE_SECONDS = 600              # the person has 10 minutes on Google's page
DEFAULT_NEXT = "/app"


class GoogleLoginFailed(Exception):
    """code: not_configured | cancelled | expired | failed | unverified | closed | rate_limited | disabled | taken"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class GoogleLogin:
    token: str                   # the session token (-> the session cookie)
    user: UserInfo
    next_path: str               # where the web app continues


def state_key(state: str) -> str:
    return "google-login:" + hashlib.sha256(state.encode()).hexdigest()


def pkce_challenge(verifier: str) -> str:
    """S256: base64url(sha256(verifier)) without '='. Google gets this; only we know the verifier."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def safe_next(path: str | None) -> str:
    """A path inside this site, or /app. Never 'https://evil.example' or '//evil.example' (an open redirect)."""
    if not path or not path.startswith("/") or path.startswith(("//", "/\\")) or any(c in path for c in "\r\n\\"):
        return DEFAULT_NEXT
    return path[:500]


class GoogleLoginService:
    def __init__(self, google: GoogleOAuthClient | None, auth: AuthService, redis, redirect_uri: str):
        self.google = google                     # None: GOOGLE_CLIENT_ID / _SECRET not set
        self.auth = auth
        self.redis = redis
        self.redirect_uri = redirect_uri

    @property
    def enabled(self) -> bool:
        return self.google is not None

    async def start(self, next_path: str | None) -> tuple[str, str]:
        """(Google's URL to send the browser to, the state for the browser's cookie)."""
        if self.google is None:
            raise GoogleLoginFailed("not_configured")
        state, verifier, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(64), secrets.token_urlsafe(16)
        await self.redis.set(state_key(state), json.dumps({"verifier": verifier, "nonce": nonce,
                                                           "next": safe_next(next_path)}), ex=STATE_SECONDS)
        url = self.google.authorize_url(redirect_uri=self.redirect_uri, state=state,
                                        code_challenge=pkce_challenge(verifier), nonce=nonce)
        return url, state

    async def finish(self, *, code: str | None, state: str | None, cookie_state: str | None, error: str | None,
                     client_ip: str) -> GoogleLogin:
        if self.google is None:
            raise GoogleLoginFailed("not_configured")
        if not state:
            raise GoogleLoginFailed("expired")
        saved = await self._take_state(state)        # used once, whatever happens next
        if error:                                    # e.g. access_denied: the person clicked Cancel
            raise GoogleLoginFailed("cancelled" if error == "access_denied" else "failed")
        if saved is None or not cookie_state or not secrets.compare_digest(cookie_state, state):
            raise GoogleLoginFailed("expired")       # too old, used already, or started in another browser
        if not code:
            raise GoogleLoginFailed("failed")
        try:
            identity = await self.google.exchange(code=code, code_verifier=saved["verifier"],
                                                  redirect_uri=self.redirect_uri, nonce=saved["nonce"])
        except GoogleOAuthError as e:
            log.warning("google login: %s", e)
            raise GoogleLoginFailed("failed") from e
        try:
            token, user = await self.auth.login_with_google(identity, client_ip)
        except TooManyAttemptsError as e:
            raise GoogleLoginFailed("rate_limited") from e
        except ForbiddenError as e:
            raise GoogleLoginFailed("closed") from e
        except ConflictError as e:
            raise GoogleLoginFailed("taken") from e
        except InvalidInputError as e:               # an email our check refuses
            raise GoogleLoginFailed("failed") from e
        except AuthError as e:
            raise GoogleLoginFailed("unverified" if not identity.email_verified else "disabled") from e
        return GoogleLogin(token=token, user=user, next_path=saved["next"])

    async def _take_state(self, state: str) -> dict | None:
        value = await self.redis.getdel(state_key(state))   # one step: two callbacks can't both use it
        if value is None:
            return None
        try:
            return json.loads(value)
        except ValueError:
            return None
