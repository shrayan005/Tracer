"""
Admin login (11 Dec 2026): admins are SEPARATE accounts (admin_accounts), not research users with a flag.

    accounts   made only on the server (`python -m app.cli admin create EMAIL`); no sign-up, no Google, no reset by
               email. A user session can never reach the admin API, and an admin can't use the research app.
    password   argon2, like users (check_password: 10-128 characters). An unknown email still costs one hash check,
               and every failure says the same thing, so the login page doesn't tell which emails are admins.
    session    a random token in its own httpOnly cookie, path /api/admin (the browser sends it nowhere else) and
               SameSite=strict. Redis keeps only its SHA-256. Shorter than a user's: admin_idle_minutes unused, and
               never past admin_session_hours after the login. A new password or a disabled account ends them all.
    guessing   the app's token-bucket limiter, per IP and per email (admin_login_per_*_per_hour): 429 with
               Retry-After, refilling steadily, so a stranger slows an admin's login down but never locks it for good.
"""

import asyncio
import hashlib
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from app.domain.errors import AuthError, ConflictError, NotFoundError, TooManyAttemptsError
from app.domain.schemas import AdminMe
from app.integrations.limits.rate_limiter import Rate, RateLimiter, retry_after
from app.repositories.admin_account_repository import AdminAccountRepository
from app.repositories.models import AdminAccount
from app.repositories.session import UnitOfWork
from app.services.auth_service import check_email, check_password, dummy_hash

WRONG = "wrong email or password"


@dataclass
class AdminAuthSettings:
    idle_minutes: int = 60
    session_hours: int = 12
    login_per_ip_per_hour: int = 10
    login_per_email_per_hour: int = 5


def session_key(token: str) -> str:
    return "admin-session:" + hashlib.sha256(token.encode()).hexdigest()


def revoked_key(admin_id: int) -> str:
    return f"admin-sessions-revoked:{admin_id}"


def to_me(account: AdminAccount) -> AdminMe:
    return AdminMe(id=account.id, email=account.email, created_at=account.created_at,
                   last_login_at=account.last_login_at)


class AdminAuthService:
    def __init__(self, unit_of_work: UnitOfWork, redis, settings: AdminAuthSettings | None = None,
                 hasher: PasswordHasher | None = None, clock=time.time, limiter: RateLimiter | None = None):
        self.unit_of_work = unit_of_work
        self.redis = redis
        self.settings = settings or AdminAuthSettings()
        self.hasher = hasher or PasswordHasher()
        self.clock = clock
        self.limiter = limiter or RateLimiter({})

    # ---------- login ----------

    async def login(self, email: str, password: str, client_ip: str) -> tuple[str, AdminMe]:
        """(session token, the admin), or AuthError (always the same words) / TooManyAttemptsError (429)."""
        email = email.strip().lower()
        s = self.settings
        await self._limit("admin-login-ip", client_ip, s.login_per_ip_per_hour)
        await self._limit("admin-login-email", email, s.login_per_email_per_hour)
        async with self.unit_of_work() as session:
            account = await AdminAccountRepository(session).get_by_email(email)
            ok = await self._verify(account.password_hash if account else None, password)
            if not ok or account is None or not account.is_active:
                raise AuthError(WRONG)
            account.last_login_at = datetime.now(timezone.utc)
            me = to_me(account)
        return await self._new_session(me.id), me

    async def _limit(self, name: str, subject: str, per_hour: int) -> None:
        if not per_hour:
            return
        wait = await self.limiter.try_acquire(name, subject, rate=Rate(per_hour / 3600, per_hour, f"{per_hour}/h"))
        if wait:
            seconds = retry_after(wait)
            raise TooManyAttemptsError(f"too many admin login attempts: try again in {-(-seconds // 60)} minutes",
                                       retry_after=seconds)

    async def _verify(self, password_hash: str | None, password: str) -> bool:
        if password_hash is None:                  # unknown email: the same work as a real check
            await asyncio.to_thread(self._safe_verify, await dummy_hash(self.hasher), password)
            return False
        return await asyncio.to_thread(self._safe_verify, password_hash, password)

    def _safe_verify(self, password_hash: str, password: str) -> bool:
        try:
            return self.hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    # ---------- sessions ----------

    async def _new_session(self, admin_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        await self.redis.set(session_key(token), f"{admin_id}:{now!r}", ex=self._ttl(now))
        return token

    def _ttl(self, created_at: float) -> int:
        s = self.settings
        left = int(created_at + s.session_hours * 3600 - self.clock())
        return min(s.idle_minutes * 60, left)

    async def admin_id_for(self, token: str | None) -> int | None:
        """The logged-in admin's id, or None. Each use slides the idle expiry, up to the absolute end."""
        if not token:
            return None
        key = session_key(token)
        value = await self.redis.get(key)
        if value is None:
            return None
        admin_id, _, created = (value.decode() if isinstance(value, bytes) else str(value)).partition(":")
        created_at = float(created or 0)
        ttl = self._ttl(created_at)
        revoked = await self.redis.get(revoked_key(int(admin_id)))
        if ttl <= 0 or (revoked is not None and created_at < float(revoked)):
            await self.redis.delete(key)
            return None
        await self.redis.expire(key, ttl)
        return int(admin_id)

    async def me(self, admin_id: int) -> AdminMe:
        """The admin, or AuthError if the account was disabled or deleted (its sessions stop at once)."""
        async with self.unit_of_work() as session:
            account = await AdminAccountRepository(session).get(admin_id)
            if account is None or not account.is_active:
                raise AuthError("admin login required")
            return to_me(account)

    async def logout(self, token: str | None) -> None:
        if token:
            await self.redis.delete(session_key(token))

    async def end_all_sessions(self, admin_id: int) -> None:
        await self.redis.set(revoked_key(admin_id), repr(self.clock()), ex=self.settings.session_hours * 3600)

    # ---------- accounts (the server's CLI only) ----------

    async def create(self, email: str, password: str) -> AdminMe:
        email = check_email(email)
        check_password(password)
        password_hash = await asyncio.to_thread(self.hasher.hash, password)
        async with self.unit_of_work() as session:
            accounts = AdminAccountRepository(session)
            if await accounts.get_by_email(email) is not None:
                raise ConflictError(f"an admin with email {email} already exists")
            return to_me(await accounts.create(email, password_hash))

    async def set_password(self, email: str, password: str) -> AdminMe:
        check_password(password)
        password_hash = await asyncio.to_thread(self.hasher.hash, password)
        async with self.unit_of_work() as session:
            account = await self._get(session, email)
            account.password_hash = password_hash
            me = to_me(account)
        await self.end_all_sessions(me.id)
        return me

    async def set_active(self, email: str, active: bool) -> AdminMe:
        async with self.unit_of_work() as session:
            account = await self._get(session, email)
            account.is_active = active
            me = to_me(account)
        if not active:
            await self.end_all_sessions(me.id)
        return me

    async def list(self) -> list[tuple[AdminMe, bool]]:
        async with self.unit_of_work() as session:
            return [(to_me(a), a.is_active) for a in await AdminAccountRepository(session).all()]

    @staticmethod
    async def _get(session, email: str) -> AdminAccount:
        account = await AdminAccountRepository(session).get_by_email(email)
        if account is None:
            raise NotFoundError(f"no admin with email {email!r}")
        return account
