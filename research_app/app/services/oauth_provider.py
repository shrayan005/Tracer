"""
OAuth for MCP clients (3 Dec 2026): Tracer is its own authorization server, so an MCP client (Claude Code, the
Inspector, later claude.ai) gets a token by sending the user through a login + "Allow?" page instead of the user
pasting one. The MCP SDK runs the protocol (discovery, /register, /authorize, /token, /revoke, PKCE checks);
this class is the "provider" it calls: where clients, codes and tokens live, and what makes them valid.

The flow, and where each piece is stored:

    client  -> POST /register            register_client       oauth_clients (DB)      anyone may register:
                                                                                       it grants nothing yet
    browser -> GET  /authorize            authorize             Redis, 10 min          the request waits for
            -> 302  /oauth/consent?request=...                                         the user's decision
    user logs in, clicks Allow            approve               Redis, 5 min           a one-time CODE, tied
            -> 302  <client's redirect_uri>?code=...&state=...&iss=...                 to the user + PKCE hash
    client  -> POST /token (code + PKCE secret)                 oauth_tokens (DB)      access (1 h) + refresh
                                          exchange_authorization_code                  (30 d), hashes only
    client  -> POST /mcp  Bearer tro_...  load_access_token     every request          the user = the token's
    client  -> POST /token (refresh)      exchange_refresh_token                       rotation: old pair off

Security rules this class adds to the SDK's own checks (the SDK already checks PKCE, expiry, redirect_uri and
that a code / refresh token belongs to the client using it):

    one-time      a code and a pending request are deleted when used (Redis GETDEL / DELETE), so a second use
                  of the same code fails even in a race.
    hashes only   tokens are stored as SHA-256, like sessions and personal tokens: a database leak gives nothing.
    rotation      each refresh revokes the grant's tokens and issues a new pair in the same grant. A refresh
                  token seen AGAIN after it was used was copied: the whole grant is revoked (theft detection).
    locked users  every token check joins users.is_active: locking a user stops all their apps at once.
    iss           the redirect carries the issuer (RFC 9207), so a client talking to several authorization
                  servers can't be tricked into sending one server's code to another ("mix-up" attack).

OAuth is the ONLY way in over HTTP: there are no pasted personal tokens (removed 3 Dec 2026).
"""

import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, TokenError,
                                      construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull
from mcp.shared.auth import OAuthToken as TokenResponse
from pydantic import AnyUrl

from app.common.logging import get_logger
from app.domain.errors import NotFoundError
from app.repositories.oauth_repository import OAuthRepository
from app.repositories.session import UnitOfWork
from app.repositories.user_repository import UserRepository

log = get_logger(__name__)

ACCESS_PREFIX = "tro_"          # Tracer OAuth access token
REFRESH_PREFIX = "trr_"         # Tracer OAuth refresh token


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def request_key(request_id: str) -> str:
    return f"oauth-request:{request_id}"


def code_key(code: str) -> str:
    return "oauth-code:" + hash_token(code)          # Redis never holds a usable code either


@dataclass
class OAuthSettings:
    issuer: str                       # "http://localhost:8010": in the metadata and in every redirect (iss)
    consent_url: str                  # our login + "Allow?" page
    scope: str = "tracer"
    access_minutes: int = 60
    refresh_days: int = 30
    code_seconds: int = 300           # the client swaps the code for tokens right away; 5 min is generous
    request_seconds: int = 600        # time to log in and decide


class TracerAccessToken(AccessToken):
    grant_id: str


class TracerRefreshToken(RefreshToken):
    grant_id: str


@dataclass
class PendingAuthorization:
    """An /authorize request waiting for the user's decision: what the consent page shows."""
    request_id: str
    client_id: str
    client_name: str | None
    redirect_uri: str
    redirect_uri_provided_explicitly: bool
    state: str | None
    scopes: list[str]
    code_challenge: str
    resource: str | None


class TracerOAuthProvider:
    def __init__(self, unit_of_work: UnitOfWork, redis, settings: OAuthSettings,
                 clock: Callable[[], float] = time.time):
        self.unit_of_work = unit_of_work
        self.redis = redis
        self.settings = settings
        self.clock = clock

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    # ---------- clients (dynamic registration) ----------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        async with self.unit_of_work() as session:
            row = await OAuthRepository(session).get_client(client_id)
            return OAuthClientInformationFull.model_validate(row.info) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        name = (client_info.client_name or "").strip()[:200] or None
        async with self.unit_of_work() as session:
            await OAuthRepository(session).add_client(client_info.client_id, name,
                                                      client_info.model_dump(mode="json", exclude_none=True))
        log.info("OAuth client registered: %s (%s)", client_info.client_id, name)

    # ---------- the user's decision ----------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """The SDK checked the client and its redirect_uri; park the request and send the browser to our page."""
        request_id = secrets.token_urlsafe(24)
        pending = {"client_id": client.client_id, "client_name": client.client_name,
                   "redirect_uri": str(params.redirect_uri),
                   "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                   "state": params.state, "scopes": params.scopes or [self.settings.scope],
                   "code_challenge": params.code_challenge, "resource": params.resource}
        await self.redis.set(request_key(request_id), json.dumps(pending), ex=self.settings.request_seconds)
        return construct_redirect_uri(self.settings.consent_url, request=request_id)

    async def pending(self, request_id: str) -> PendingAuthorization | None:
        raw = await self.redis.get(request_key(request_id)) if request_id else None
        return PendingAuthorization(request_id=request_id, **json.loads(raw)) if raw else None

    async def _take(self, request_id: str) -> PendingAuthorization:
        """The pending request, removed at once: one decision per request, even if Allow is clicked twice."""
        raw = await self.redis.getdel(request_key(request_id)) if request_id else None
        if raw is None:
            raise NotFoundError("this sign-in request expired or was already answered: start again from your app")
        return PendingAuthorization(request_id=request_id, **json.loads(raw))

    async def approve(self, request_id: str, user_id: int) -> str:
        """The user clicked Allow: a one-time code for THIS user, and the URL that takes it back to the client."""
        p = await self._take(request_id)
        code = secrets.token_urlsafe(32)                                  # 256 bits (the SDK asks for >= 128)
        auth_code = AuthorizationCode(
            code=code, scopes=p.scopes, expires_at=self.clock() + self.settings.code_seconds,
            client_id=p.client_id, code_challenge=p.code_challenge, redirect_uri=AnyUrl(p.redirect_uri),
            redirect_uri_provided_explicitly=p.redirect_uri_provided_explicitly, resource=p.resource,
            subject=str(user_id))
        await self.redis.set(code_key(code), auth_code.model_dump_json(), ex=self.settings.code_seconds)
        log.info("OAuth: user %s allowed client %s", user_id, p.client_id)
        return construct_redirect_uri(p.redirect_uri, code=code, state=p.state, iss=self.settings.issuer)

    async def deny(self, request_id: str) -> str:
        p = await self._take(request_id)
        return construct_redirect_uri(p.redirect_uri, error="access_denied",
                                      error_description="the user did not allow access", state=p.state,
                                      iss=self.settings.issuer)

    # ---------- code -> tokens ----------

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        raw = await self.redis.get(code_key(authorization_code))
        return AuthorizationCode.model_validate_json(raw) if raw else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> TokenResponse:
        # The SDK already checked expiry, client, redirect_uri and PKCE. DELETE makes the code one-time: of two
        # requests racing with the same code, only one deletes it.
        if not await self.redis.delete(code_key(authorization_code.code)):
            raise TokenError(error="invalid_grant", error_description="authorization code already used")
        async with self.unit_of_work() as session:
            return await self._issue(session, client.client_id, int(authorization_code.subject),
                                     authorization_code.scopes, authorization_code.resource,
                                     grant_id=secrets.token_hex(16))

    async def _issue(self, session, client_id: str, user_id: int, scopes: list[str], resource: str | None,
                     grant_id: str) -> TokenResponse:
        user = await UserRepository(session).get(user_id)
        if user is None or not user.is_active:
            raise TokenError(error="invalid_grant", error_description="the user is locked or no longer exists")
        now = self._now()
        access = ACCESS_PREFIX + secrets.token_urlsafe(32)
        refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
        repo = OAuthRepository(session)
        common = dict(grant_id=grant_id, client_id=client_id, user_id=user_id, scopes=" ".join(scopes),
                      resource=resource)
        await repo.add_token(kind="access", token_hash=hash_token(access),
                             expires_at=now + timedelta(minutes=self.settings.access_minutes), **common)
        await repo.add_token(kind="refresh", token_hash=hash_token(refresh),
                             expires_at=now + timedelta(days=self.settings.refresh_days), **common)
        return TokenResponse(access_token=access, expires_in=self.settings.access_minutes * 60,
                             scope=" ".join(scopes), refresh_token=refresh)

    # ---------- refresh ----------

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> TracerRefreshToken | None:
        if not refresh_token.startswith(REFRESH_PREFIX):
            return None
        async with self.unit_of_work() as session:
            repo = OAuthRepository(session)
            found = await repo.find_token(hash_token(refresh_token), "refresh")
            if found is None:
                return None
            row, user = found
            if row.revoked_at is not None:
                # A refresh token works ONCE. Seeing a used one again means someone has a copy: stop the grant,
                # so neither the thief nor the real client (who must log in again) keeps access.
                stopped = await repo.revoke_grant(row.grant_id, self._now())
                if stopped:
                    log.warning("OAuth: refresh token reused for grant %s (client %s, user %s): grant revoked",
                                row.grant_id, row.client_id, row.user_id)
                return None
            if not user.is_active:
                return None
            return TracerRefreshToken(token=refresh_token, client_id=row.client_id, scopes=row.scopes.split(),
                                      expires_at=int(row.expires_at.timestamp()), resource=row.resource,
                                      subject=str(row.user_id), grant_id=row.grant_id)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: TracerRefreshToken,
                                     scopes: list[str]) -> TokenResponse:
        """Rotation: the grant's current tokens stop and a new pair starts, in ONE transaction."""
        async with self.unit_of_work() as session:
            if not await OAuthRepository(session).revoke_grant(refresh_token.grant_id, self._now()):
                raise TokenError(error="invalid_grant", error_description="refresh token already used")
            return await self._issue(session, client.client_id, int(refresh_token.subject), scopes,
                                     refresh_token.resource, grant_id=refresh_token.grant_id)

    # ---------- every MCP request ----------

    async def load_access_token(self, token: str) -> TracerAccessToken | None:
        """Called by the SDK's Bearer middleware on EVERY /mcp request."""
        if not token.startswith(ACCESS_PREFIX):
            return None
        async with self.unit_of_work() as session:
            found = await OAuthRepository(session).find_token(hash_token(token), "access")
        if found is None:
            return None
        row, user = found
        if row.revoked_at is not None or row.expires_at <= self._now() or not user.is_active:
            return None
        return TracerAccessToken(token=token, client_id=row.client_id, scopes=row.scopes.split(),
                                 expires_at=int(row.expires_at.timestamp()), resource=row.resource,
                                 subject=str(row.user_id), grant_id=row.grant_id)

    async def revoke_token(self, token: TracerAccessToken | TracerRefreshToken) -> None:
        """POST /revoke with either token: the whole grant stops (access + refresh)."""
        async with self.unit_of_work() as session:
            await OAuthRepository(session).revoke_grant(token.grant_id, self._now())

    # ---------- for the user (CLI) ----------

    async def connected_apps(self, user_id: int) -> list[tuple[str, str | None, datetime, datetime]]:
        async with self.unit_of_work() as session:
            return await OAuthRepository(session).connected_clients(user_id, self._now())

    async def delete_expired_tokens(self, older_than: timedelta = timedelta(days=1)) -> int:
        """Housekeeping (the worker runs it daily, or `cli oauth cleanup`): tokens that expired more than
        `older_than` ago are useless (every check refuses them), so their rows go. Returns how many."""
        async with self.unit_of_work() as session:
            return await OAuthRepository(session).delete_expired(self._now() - older_than)

    async def disconnect(self, user_id: int, client_id: str) -> int:
        async with self.unit_of_work() as session:
            stopped = await OAuthRepository(session).revoke_client_for_user(user_id, client_id, self._now())
        if not stopped:
            raise NotFoundError(f"no app {client_id} is connected to this user")
        return stopped
