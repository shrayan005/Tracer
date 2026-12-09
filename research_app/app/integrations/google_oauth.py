"""
Log in with Google (9 Dec 2026): the two calls to Google in the OAuth "authorization code" flow, with PKCE.

    1. authorize_url   the browser goes to Google's page with our client id, a random `state`, a PKCE challenge
                       and a `nonce`. The person picks an account; Google sends the browser back with a `code`.
    2. exchange        the server (never the browser) swaps the code for tokens: it sends the client SECRET and the
                       PKCE verifier, so a stolen code is useless to anyone else. Google answers with an ID token.

The ID token is a JWT: three base64 parts, header.claims.signature. Its signature is NOT checked here, on purpose:
OpenID Connect Core 3.1.3.7 lets a client skip it when the token came straight from the token endpoint over TLS
(httpx checks Google's certificate, so the token can only be Google's). The claims still are: the issuer is
Google, the audience is OUR client id, it hasn't expired, and the nonce is the one this login started with.
"""

import base64
import json
import time
from urllib.parse import urlencode

import httpx

from app.domain.schemas import GoogleIdentity

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
CLOCK_SKEW_SECONDS = 60


class GoogleOAuthError(Exception):
    """Google refused the code, or its answer didn't check out. The message is for the log, not the user."""


class GoogleOAuthClient:
    def __init__(self, client_id: str, client_secret: str, http: httpx.AsyncClient, clock=time.time):
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http
        self.clock = clock

    def authorize_url(self, *, redirect_uri: str, state: str, code_challenge: str, nonce: str) -> str:
        return AUTHORIZE_URL + "?" + urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",          # always show the account picker (several Google accounts)
        })

    async def exchange(self, *, code: str, code_verifier: str, redirect_uri: str, nonce: str) -> GoogleIdentity:
        try:
            response = await self.http.post(TOKEN_URL, data={
                "grant_type": "authorization_code", "code": code, "code_verifier": code_verifier,
                "redirect_uri": redirect_uri, "client_id": self.client_id, "client_secret": self.client_secret,
            }, headers={"Accept": "application/json"}, timeout=15)
        except httpx.HTTPError as e:
            raise GoogleOAuthError(f"token request failed: {type(e).__name__}") from e
        if response.status_code != 200:
            raise GoogleOAuthError(f"token endpoint said {response.status_code}: {response.text[:200]}")
        id_token = (response.json() or {}).get("id_token")
        if not isinstance(id_token, str):
            raise GoogleOAuthError("no id_token in the answer")
        return self.check_claims(jwt_claims(id_token), nonce)

    def check_claims(self, claims: dict, nonce: str) -> GoogleIdentity:
        if claims.get("iss") not in ISSUERS:
            raise GoogleOAuthError(f"wrong issuer {claims.get('iss')!r}")
        audience = claims.get("aud")
        if self.client_id not in (audience if isinstance(audience, list) else [audience]):
            raise GoogleOAuthError("the token is for another app")
        if float(claims.get("exp", 0)) < self.clock() - CLOCK_SKEW_SECONDS:
            raise GoogleOAuthError("the token has expired")
        if claims.get("nonce") != nonce:
            raise GoogleOAuthError("wrong nonce")
        if not claims.get("sub") or not claims.get("email"):
            raise GoogleOAuthError("no account id or email in the token")
        verified = claims.get("email_verified")
        return GoogleIdentity(sub=str(claims["sub"]), email=str(claims["email"]),
                              email_verified=verified is True or verified == "true",
                              name=claims.get("name") or None)


def jwt_claims(token: str) -> dict:
    """The middle part of a JWT, decoded (base64url without padding -> JSON). No signature check: see the top."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError) as e:
        raise GoogleOAuthError("the id_token is not a JWT") from e
    if not isinstance(claims, dict):
        raise GoogleOAuthError("the id_token is not a JWT")
    return claims
