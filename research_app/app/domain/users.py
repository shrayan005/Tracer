"""Users and their LLM usage."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


# ---------- Users (step 7.3) ----------

class UserInfo(BaseModel):
    """Who is logged in (never the password hash)."""
    id: int
    email: str
    display_name: str | None = None


class AuthProviders(BaseModel):
    """What the login page may offer: the Google button only when Google login is set up (9 Dec 2026)."""
    google: bool
    registration_open: bool
    password_reset: bool = False      # email is set up: "Forgot password?" works (codes are sent too)


class CodeChallenge(BaseModel):
    """Step 2 of a login or sign-up (9 Dec 2026): a 6-digit code was emailed. Send it back with `challenge`
    (POST /api/auth/verify). No session exists until then."""
    challenge: str                    # random id of this attempt (not secret on its own: the code is)
    purpose: Literal["login", "signup"]
    email_hint: str                   # where the code went, partly hidden: "an***@gmail.com"
    expires_in: int                   # seconds the code stays valid
    resend_after: int                 # seconds until "send a new code" works


class Notice(BaseModel):
    """A plain answer with nothing else to return (e.g. 'if the account exists, we sent a link')."""
    detail: str


class GoogleIdentity(BaseModel):
    """Who Google says signed in: the claims of the ID token, already checked (integrations/google_oauth.py)."""
    sub: str                         # Google's id for the account: never changes, unlike the email
    email: str
    email_verified: bool
    name: str | None = None


class ProviderUsage(BaseModel):
    """One LLM provider's share of a user's calls today: which provider did the work, and which one fails."""
    provider: str                    # groq / gemini / openrouter
    ok_calls: int
    failed_calls: int                # 429s, timeouts, 5xx... (each attempt counts; the gateway may have recovered)
    tokens: int                      # successful calls, embeddings left out (as in the budget)
    last_error: str | None = None
    last_error_at: datetime | None = None


class UsageInfo(BaseModel):
    """A user's LLM use today (UTC) against their daily budget (step 7.4)."""
    tokens_today: int
    cost_today_usd: float
    daily_budget: int                # 0 = no limit
    remaining: int | None            # None = no limit
    resets_at: datetime              # next midnight UTC
    providers: list[ProviderUsage] = []


# ---------- Connected apps (3 Dec 2026) ----------

class ConnectedApp(BaseModel):
    """An app (an MCP client such as Claude Code or claude.ai) that logged in through OAuth and can still act as
    the user: it holds a refresh token that works. The name is SELF-DECLARED by the app when it registered."""
    client_id: str
    name: str | None = None
    connected_at: datetime          # the first login of the tokens still in use
    last_active_at: datetime        # the last time it got new tokens (a login, or an hourly refresh while in use)
