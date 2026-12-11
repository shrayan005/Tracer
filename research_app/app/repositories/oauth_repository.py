"""Data access for oauth_clients and oauth_tokens (OAuth for MCP clients, 3 Dec 2026)."""

from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import OAuthClient, OAuthToken, User


class OAuthRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    # ---------- clients ----------

    async def get_client(self, client_id: str) -> OAuthClient | None:
        return await self.session.get(OAuthClient, client_id)

    async def add_client(self, client_id: str, client_name: str | None, info: dict) -> None:
        self.session.add(OAuthClient(client_id=client_id, client_name=client_name, info=info))
        await self.session.flush()

    # ---------- tokens ----------

    async def add_token(self, *, grant_id: str, kind: str, token_hash: str, client_id: str, user_id: int,
                        scopes: str, resource: str | None, expires_at: datetime) -> None:
        self.session.add(OAuthToken(grant_id=grant_id, kind=kind, token_hash=token_hash, client_id=client_id,
                                    user_id=user_id, scopes=scopes, resource=resource, expires_at=expires_at))
        await self.session.flush()

    async def find_token(self, token_hash: str, kind: str) -> tuple[OAuthToken, User] | None:
        """The token and its user, revoked or expired ones too (the provider decides what that means)."""
        row = (await self.session.execute(
            select(OAuthToken, User).join(User, User.id == OAuthToken.user_id)
            .where(OAuthToken.token_hash == token_hash, OAuthToken.kind == kind))).first()
        return (row[0], row[1]) if row else None

    async def revoke_grant(self, grant_id: str, now: datetime) -> int:
        """Every still-valid token of the grant stops now. Returns how many."""
        result = await self.session.execute(
            update(OAuthToken).where(OAuthToken.grant_id == grant_id, OAuthToken.revoked_at.is_(None))
            .values(revoked_at=now))
        return result.rowcount

    async def delete_expired(self, before: datetime) -> int:
        """Delete tokens that expired before `before`. Revoked tokens stay until they expire: a revoked refresh
        token seen again is how theft is detected (it then stops the whole grant)."""
        result = await self.session.execute(delete(OAuthToken).where(OAuthToken.expires_at < before))
        return result.rowcount or 0

    async def revoke_client_for_user(self, user_id: int, client_id: str, now: datetime) -> int:
        result = await self.session.execute(
            update(OAuthToken).where(OAuthToken.user_id == user_id, OAuthToken.client_id == client_id,
                                     OAuthToken.revoked_at.is_(None)).values(revoked_at=now))
        return result.rowcount

    async def revoke_all_for_user(self, user_id: int, now: datetime) -> int:
        """Every still-valid token of every app the user connected stops now (a password reset, a lock)."""
        result = await self.session.execute(
            update(OAuthToken).where(OAuthToken.user_id == user_id, OAuthToken.revoked_at.is_(None))
            .values(revoked_at=now))
        return result.rowcount or 0

    async def connected_clients(self, user_id: int, now: datetime) -> list[tuple[str, str | None, datetime, datetime]]:
        """(client id, name, first login, last token issued) for clients the user has a refresh token for that
        still works: the apps that can still act as the user."""
        rows = await self.session.execute(
            select(OAuthToken.client_id, OAuthClient.client_name, func.min(OAuthToken.created_at),
                   func.max(OAuthToken.created_at))
            .join(OAuthClient, OAuthClient.client_id == OAuthToken.client_id)
            .where(OAuthToken.user_id == user_id, OAuthToken.kind == "refresh",
                   OAuthToken.revoked_at.is_(None), OAuthToken.expires_at > now)
            .group_by(OAuthToken.client_id, OAuthClient.client_name)
            .order_by(func.max(OAuthToken.created_at).desc()))
        return [tuple(r) for r in rows]
