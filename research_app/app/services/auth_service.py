"""
Login (step 7.3): email + password, sessions in Redis, a cookie in the browser.

    password    stored only as an argon2 hash (slow on purpose: guessing is expensive). Hashing runs in a
                thread so it never blocks the event loop.
    session     a random token (256 bits) in an httpOnly cookie: JavaScript can't read it, so an XSS bug
                can't steal it. Redis stores only the token's SHA-256 (-> "user id:created at"), so a Redis
                leak gives no usable tokens. Sessions slide: each use extends them, but never past
                session_max_days after the login; logout deletes them; a password reset ends them all.
    guessing    failed logins are counted per email and per IP in Redis. Per IP: too many in the window ->
                429 until the window ends. Per email: after max_failures_per_email, each further failure
                locks the email for a while that doubles (lock_base_seconds, 2x, 4x, ...) up to
                lock_max_minutes, and the lock EXPIRES by itself, so a stranger can slow a victim's login
                down but never lock it for good. The client IP is only real behind a proxy if uvicorn runs
                with --proxy-headers --forwarded-allow-ips=<the proxy's IP> (README).
    sign-up     at most register_max_per_ip attempts per IP per hour (the LLM keys are shared).
    leaks       "wrong email or password" for every failure, and an unknown email still costs one hash
                check, so neither the message nor the timing says which emails have accounts.
    Google      (9 Dec 2026) login_with_google: same sessions; the OAuth steps are in google_login_service.py.
"""

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.domain.errors import (AuthError, ConflictError, ForbiddenError, InvalidInputError,
                               TooManyAttemptsError)
from app.domain.schemas import GoogleIdentity, UserInfo
from app.repositories.session import UnitOfWork
from app.repositories.user_repository import UserRepository

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD, MAX_PASSWORD = 10, 128
WRONG = "wrong email or password"


@dataclass
class AuthSettings:
    session_days: int = 14                  # sliding: this long after the LAST use ...
    session_max_days: int = 30              # ... but never longer than this after the login
    max_failures_per_email: int = 5         # then the email's lock starts (and doubles per further failure)
    max_failures_per_ip: int = 20
    failure_window_minutes: int = 15
    lock_base_seconds: int = 30             # the email's first lock; then 60, 120, ... up to lock_max_minutes
    lock_max_minutes: int = 15
    registration_open: bool = True
    register_max_per_ip: int = 5            # sign-up attempts per IP per hour (0 = no limit)


def token_key(token: str) -> str:
    return "session:" + hashlib.sha256(token.encode()).hexdigest()


def revoked_key(user_id: int) -> str:
    return f"sessions-revoked:{user_id}"     # sessions created before this moment are no longer valid


class AuthService:
    def __init__(self, unit_of_work: UnitOfWork, redis, settings: AuthSettings | None = None,
                 hasher: PasswordHasher | None = None, clock=time.time):
        self.unit_of_work = unit_of_work
        self.redis = redis
        self.settings = settings or AuthSettings()
        self.hasher = hasher or PasswordHasher()
        self.clock = clock
        self._dummy_hash: str | None = None          # for unknown emails: same work as a real check

    # ---------- passwords ----------

    async def hash_password(self, password: str) -> str:
        check_password(password)
        return await asyncio.to_thread(self.hasher.hash, password)

    async def _verify(self, password_hash: str | None, password: str) -> bool:
        if password_hash is None:                    # unknown email, or an account without a password
            self._dummy_hash = self._dummy_hash or await asyncio.to_thread(self.hasher.hash, "not-a-real-password")
            password_hash = self._dummy_hash
            await asyncio.to_thread(self._safe_verify, password_hash, password)
            return False
        return await asyncio.to_thread(self._safe_verify, password_hash, password)

    def _safe_verify(self, password_hash: str, password: str) -> bool:
        try:
            return self.hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    # ---------- accounts ----------

    async def register(self, email: str, password: str, display_name: str | None = None,
                       client_ip: str | None = None) -> UserInfo:
        """client_ip: the web sign-up (rate-limited per IP, refused while registration is closed);
        None = the admin's CLI (`cli users add`): not limited, and works with REGISTRATION_OPEN=false,
        which is exactly when the admin has to add the accounts."""
        if client_ip is not None:
            if not self.settings.registration_open:
                raise ForbiddenError("registration is closed: ask the admin for an account")
            await self._count_registration(client_ip)
        email = check_email(email)
        password_hash = await self.hash_password(password)
        async with self.unit_of_work() as session:
            users = UserRepository(session)
            if await users.get_by_email(email) is not None:
                # This DOES tell a caller that the email has an account. Kept on purpose: with open sign-up
                # and no email verification there is no inbox to send "you already have an account" to, so
                # a generic "check your email" answer would leave real users stuck. The per-IP sign-up
                # limit above keeps probing slow. With email verification, answer the same in both cases.
                raise ConflictError("an account with this email already exists")
            user = await users.create(email, password_hash, display_name)
            return UserInfo(id=user.id, email=user.email, display_name=user.display_name)

    async def set_password(self, email: str, password: str) -> UserInfo:
        """Admin/CLI: give an existing user (e.g. the local CLI user) a password, or reset it.
        Every session the user has is ended: a reset after a leak must lock the old sessions out."""
        password_hash = await self.hash_password(password)
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get_by_email(email)
            if user is None:
                raise InvalidInputError(f"no user with email {email!r}")
            user.password_hash = password_hash
            info = UserInfo(id=user.id, email=user.email, display_name=user.display_name)
        await self.end_all_sessions(info.id)
        return info

    async def end_all_sessions(self, user_id: int) -> None:
        """Every session of the user created before now stops working (no list of sessions needed)."""
        await self.redis.set(revoked_key(user_id), repr(self.clock()), ex=self.settings.session_max_days * 86400)

    async def get_user(self, user_id: int) -> UserInfo:
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get(user_id)
            if user is None or not user.is_active:
                raise AuthError("not logged in")
            return UserInfo(id=user.id, email=user.email, display_name=user.display_name)

    # ---------- sessions ----------

    async def login(self, email: str, password: str, client_ip: str) -> tuple[str, UserInfo]:
        """(session token, user). Raises AuthError (401) or TooManyAttemptsError (429)."""
        email = email.strip().lower()
        await self._check_not_blocked(email, client_ip)
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get_by_email(email)
            password_hash = user.password_hash if user is not None and user.is_active else None
            info = UserInfo(id=user.id, email=user.email, display_name=user.display_name) if user else None
        if not await self._verify(password_hash, password):
            await self._count_failure(email, client_ip)
            raise AuthError(WRONG)
        await self.redis.delete(f"login-fail:email:{email}")
        await self.redis.delete(f"login-lock:email:{email}")
        return await self._new_session(info.id), info

    async def login_with_google(self, google: GoogleIdentity, client_ip: str) -> tuple[str, UserInfo]:
        """(session token, user) for an identity Google vouched for (services/google_login_service.py).

        The user is found by Google's account id first (emails can change), then by the email. Linking an
        existing email account: that account's email was never proven (sign-up sends no email), so someone
        could have signed up with YOUR address first and set a password they know. Google proves the address
        is yours, so the link removes that password and ends the account's sessions. The owner logs in with
        Google from then on (or the admin sets a new password: `cli users set-password`).
        No account yet: created like a sign-up (registration must be open, the per-IP limit counts)."""
        if not google.email_verified:
            raise AuthError("Google has not verified this email address")
        email = check_email(google.email)
        linked = False
        async with self.unit_of_work() as session:
            users = UserRepository(session)
            user = await users.get_by_google_sub(google.sub)
            if user is None:
                user = await users.get_by_email(email)
                if user is not None:
                    if user.google_sub is not None:          # the email's account is another Google account's
                        raise ConflictError("this email's account is linked to a different Google account")
                    user.google_sub, user.password_hash, linked = google.sub, None, True
                else:
                    if not self.settings.registration_open:
                        raise ForbiddenError("registration is closed: ask the admin for an account")
                    await self._count_registration(client_ip)
                    user = await users.create(email, None, (google.name or "")[:200] or None, google_sub=google.sub)
            if not user.is_active:
                raise AuthError("this account is disabled")
            info = UserInfo(id=user.id, email=user.email, display_name=user.display_name)
        if linked:
            await self.end_all_sessions(info.id)
        return await self._new_session(info.id), info

    async def _new_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        await self.redis.set(token_key(token), f"{user_id}:{now!r}", ex=self._ttl(now))
        return token

    async def user_id_for(self, token: str | None) -> int | None:
        """The logged-in user's id, or None. Each use slides the session's expiry forward, up to its
        absolute end (session_max_days after the login)."""
        if not token:
            return None
        key = token_key(token)
        value = await self.redis.get(key)
        if value is None:
            return None
        user_id, _, created = (value.decode() if isinstance(value, bytes) else str(value)).partition(":")
        created_at = float(created or 0)             # a session from before max age existed: treated as old
        ttl = self._ttl(created_at)
        revoked = await self.redis.get(revoked_key(int(user_id)))
        if ttl <= 0 or (revoked is not None and created_at < float(revoked)):
            await self.redis.delete(key)
            return None
        await self.redis.expire(key, ttl)
        return int(user_id)

    def _ttl(self, created_at: float) -> int:
        """Seconds a session may live from now: sliding, but capped by its absolute end."""
        s = self.settings
        left = int(created_at + s.session_max_days * 86400 - self.clock())
        return min(s.session_days * 86400, left)

    async def logout(self, token: str | None) -> None:
        if token:
            await self.redis.delete(token_key(token))

    # ---------- guessing protection ----------

    async def _check_not_blocked(self, email: str, ip: str) -> None:
        s = self.settings
        ip_key = f"login-fail:ip:{ip}"
        if int(await self.redis.get(ip_key) or 0) >= s.max_failures_per_ip:
            wait = await self._seconds_left(ip_key, s.failure_window_minutes * 60)
            raise TooManyAttemptsError(f"too many failed logins: try again in {_minutes(wait)}", retry_after=wait)
        lock_key = f"login-lock:email:{email}"
        if await self.redis.get(lock_key) is not None:
            wait = await self._seconds_left(lock_key, s.lock_base_seconds)
            raise TooManyAttemptsError(f"too many failed logins for this account: try again in {_minutes(wait)}",
                                       retry_after=wait)

    async def _count_failure(self, email: str, ip: str) -> None:
        s = self.settings
        ip_key = f"login-fail:ip:{ip}"
        if await self.redis.incr(ip_key) == 1:            # the first failure starts the IP's window
            await self.redis.expire(ip_key, s.failure_window_minutes * 60)
        email_key = f"login-fail:email:{email}"
        failures = await self.redis.incr(email_key)
        # the count is forgotten once nobody has failed for a while (window, or the longest lock if longer)
        await self.redis.expire(email_key, max(s.failure_window_minutes, s.lock_max_minutes) * 60)
        if failures >= s.max_failures_per_email:
            lock = lock_seconds(failures - s.max_failures_per_email, s.lock_base_seconds, s.lock_max_minutes * 60)
            await self.redis.set(f"login-lock:email:{email}", "1", ex=lock)

    async def _seconds_left(self, key: str, default: int) -> int:
        ttl = await self.redis.ttl(key)
        return int(ttl) if ttl and ttl > 0 else default

    async def _count_registration(self, ip: str) -> None:
        limit = self.settings.register_max_per_ip
        if not limit:
            return
        key = f"register:ip:{ip}"
        count = await self.redis.incr(key)
        if count == 1:
            await self.redis.expire(key, 3600)
        if count > limit:
            wait = await self._seconds_left(key, 3600)
            raise TooManyAttemptsError(f"too many sign-ups from your network: try again in {_minutes(wait)}",
                                       retry_after=wait)


def lock_seconds(extra_failures: int, base: int, cap: int) -> int:
    """base, 2*base, 4*base, ... never more than cap."""
    return min(cap, base * 2 ** min(extra_failures, 20))


def _minutes(seconds: int) -> str:
    return f"{seconds} seconds" if seconds < 60 else f"{-(-seconds // 60)} minutes"


def check_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 320 or not EMAIL.match(email):
        raise InvalidInputError("that is not a valid email address")
    return email


def check_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise InvalidInputError(f"the password must be {MIN_PASSWORD}-{MAX_PASSWORD} characters long")
