"""
Login (step 7.3): email + password, sessions in Redis, a cookie in the browser.

    password    stored only as an argon2 hash (slow on purpose: guessing is expensive). Hashing runs in a
                thread so it never blocks the event loop.
    session     a random token (256 bits) in an httpOnly cookie: JavaScript can't read it, so an XSS bug
                can't steal it. Redis stores only the token's SHA-256 (-> "user id:created at"), so a Redis
                leak gives no usable tokens. Sessions slide: each use extends them, but never past
                session_max_days after the login; logout deletes them; a password reset ends them all.
    guessing    failed logins are counted in Redis. Per IP: too many in the window -> 429 until the window
                ends. Per email FROM ONE IP: after max_failures_per_email, each further failure locks that
                email for that IP for a while that doubles (lock_base_seconds, 2x, 4x, ...) up to
                lock_max_minutes. Until 11 Dec 2026 that lock was per email alone, so a stranger sending 4
                wrong passwords an hour kept the owner locked out for good; now the stranger only locks
                themselves out. Per email from ALL IPs: max_failures_per_email_all_ips in the window (a
                spread-out guess) -> 429 for everyone until the window ends: costly to trigger, and it ends.
                The client IP is only real behind a proxy if uvicorn runs with --proxy-headers
                --forwarded-allow-ips=<the proxy's IP> (README).
    sign-up     at most register_max_per_ip attempts per IP per hour (the LLM keys are shared). Sign-up and reset
                requests use the app's ONE rate limiter (10 Dec 2026, limits/rate_limiter.py): a token bucket of
                N an hour, N at once, then one more every 60/N minutes (not a whole new window at once).
    leaks       "wrong email or password" for every failure, and an unknown email still costs one hash
                check, so neither the message nor the timing says which emails have accounts.
    Google      (9 Dec 2026) login_with_google: same sessions; the OAuth steps are in google_login_service.py.

Emailed codes and password reset (9 Dec 2026), only when an EmailSender is set up (SMTP_HOST):
    login code   start_login: the right password gives a CodeChallenge, not a session. A 6-digit code goes by email;
                 verify_code turns challenge + code into the session. code_max_tries wrong codes end the challenge.
    sign-up code start_signup: nothing is created until the code comes back; the pending sign-up (with the
                 password's HASH) waits in Redis. An address that already has an account gets the same answer and
                 an email saying so, so the sign-up page no longer tells strangers which addresses have accounts.
    codes        only sha256(challenge:code) is stored, compared in constant time; secrets.randbelow, not random.
    reset        forgot_password always answers the same and emails in the background (the reply's timing says
                 nothing either); the link's token works once, only its hash is stored, a newer link replaces an
                 older one, and the new password ends every session. Per-IP limit (429) + per-address limit (silent).
"""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.common.logging import get_logger
from app.domain.errors import (AuthError, ConflictError, EmailError, ForbiddenError, InvalidInputError,
                               TooManyAttemptsError, WrongCodeError)
from app.domain.schemas import CodeChallenge, GoogleIdentity, UserInfo
from app.integrations.email_sender import EmailSender
from app.integrations.limits.rate_limiter import Rate, RateLimiter, retry_after
from app.repositories.oauth_repository import OAuthRepository
from app.repositories.session import UnitOfWork
from app.repositories.user_repository import UserRepository
from app.services import auth_emails

log = get_logger(__name__)

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD, MAX_PASSWORD = 10, 128
WRONG = "wrong email or password"
EXPIRED_CODE = "this code has expired: start again"
BAD_RESET_LINK = "this reset link is invalid, already used or expired: ask for a new one"
_background: set[asyncio.Task] = set()        # emails being sent after the reply (a strong reference until done)


@dataclass
class AuthSettings:
    session_days: int = 14                  # sliding: this long after the LAST use ...
    session_max_days: int = 30              # ... but never longer than this after the login
    max_failures_per_email: int = 5         # from one IP: then that IP's lock on the email starts (and doubles)
    max_failures_per_email_all_ips: int = 50  # from all IPs together, in the window: then the email waits it out
    max_failures_per_ip: int = 20
    failure_window_minutes: int = 15
    lock_base_seconds: int = 30             # the email's first lock; then 60, 120, ... up to lock_max_minutes
    lock_max_minutes: int = 15
    registration_open: bool = True
    register_max_per_ip: int = 10           # sign-up attempts per IP per hour (0 = no limit)
    # emailed codes and reset links (only with an EmailSender)
    login_code: bool = True
    signup_code: bool = True
    code_minutes: int = 10
    code_max_tries: int = 5
    code_resend_seconds: int = 60
    code_max_sends: int = 5
    reset_link_minutes: int = 30
    reset_max_per_ip: int = 10              # per hour
    reset_max_per_email: int = 3            # per hour
    web_base_url: str = "http://localhost:5173"      # reset links point at the web app's /reset-password page


def token_key(token: str) -> str:
    return "session:" + hashlib.sha256(token.encode()).hexdigest()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def challenge_key(challenge: str) -> str:
    return "code:" + _sha(challenge)


def tries_key(challenge: str) -> str:
    return "code-tries:" + _sha(challenge)


def reset_key(token: str) -> str:
    return "pwreset:" + _sha(token)


def code_hash(challenge: str, code: str) -> str:
    """The stored form of a code: tied to its challenge, so a code is useless for any other login."""
    return _sha(f"{challenge}:{code}")


def new_code() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def email_hint(email: str) -> str:
    """'an***@gmail.com': enough to recognise your own address, not enough to read someone else's."""
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def user_info(user) -> UserInfo:
    """What the web app may know about a user row (never the password hash)."""
    return UserInfo(id=user.id, email=user.email, display_name=user.display_name)


_dummy_hashes: dict[tuple, str] = {}


async def dummy_hash(hasher: PasswordHasher) -> str:
    """A hash of nothing, made ONCE per process (per hasher cost): an unknown email must cost one verify, like a
    known one. Cached on the service object it was made on every request (dependencies build a new service per
    request), so an unknown email cost a hash AND a verify, about twice the time: the timing told which emails exist."""
    key = (hasher.time_cost, hasher.memory_cost, hasher.parallelism)
    if key not in _dummy_hashes:
        _dummy_hashes[key] = await asyncio.to_thread(hasher.hash, "not-a-real-password")
    return _dummy_hashes[key]


def revoked_key(user_id: int) -> str:
    return f"sessions-revoked:{user_id}"     # sessions created before this moment are no longer valid


class AuthService:
    def __init__(self, unit_of_work: UnitOfWork, redis, settings: AuthSettings | None = None,
                 hasher: PasswordHasher | None = None, clock=time.time, email: EmailSender | None = None,
                 limiter: RateLimiter | None = None):
        self.unit_of_work = unit_of_work
        self.limiter = limiter or RateLimiter({})   # the app passes its shared one; alone: this object's memory
        self.redis = redis
        self.settings = settings or AuthSettings()
        self.hasher = hasher or PasswordHasher()
        self.clock = clock
        self.email = email                           # None: no codes, no password reset (no SMTP set up)

    @property
    def password_reset(self) -> bool:
        return self.email is not None

    def _codes(self, purpose: str) -> bool:
        s = self.settings
        return self.email is not None and (s.login_code if purpose == "login" else s.signup_code)

    # ---------- passwords ----------

    async def hash_password(self, password: str) -> str:
        check_password(password)
        return await asyncio.to_thread(self.hasher.hash, password)

    async def _verify(self, password_hash: str | None, password: str) -> bool:
        if password_hash is None:                    # unknown email, or an account without a password
            await asyncio.to_thread(self._safe_verify, await dummy_hash(self.hasher), password)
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
            return user_info(user)

    async def set_password(self, email: str, password: str) -> UserInfo:
        """Admin/CLI: give an existing user (e.g. the local CLI user) a password, or reset it.
        Every session the user has is ended: a reset after a leak must lock the old sessions out."""
        password_hash = await self.hash_password(password)
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get_by_email(email)
            if user is None:
                raise InvalidInputError(f"no user with email {email!r}")
            user.password_hash = password_hash
            info = user_info(user)
        await self.end_all_sessions(info.id)
        return info

    async def end_all_sessions(self, user_id: int) -> None:
        """Every session of the user created before now stops working (no list of sessions needed), and so does
        every app connected over MCP (its OAuth tokens live in the database, not in Redis: until 11 Dec 2026 a
        password reset left a thief's connected app working on its 30-day refresh token)."""
        await self.redis.set(revoked_key(user_id), repr(self.clock()), ex=self.settings.session_max_days * 86400)
        async with self.unit_of_work() as session:
            revoked = await OAuthRepository(session).revoke_all_for_user(user_id, datetime.now(timezone.utc))
        if revoked:
            log.info("ended %s OAuth tokens of user %s", revoked, user_id)

    async def get_user(self, user_id: int) -> UserInfo:
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get(user_id)
            if user is None or not user.is_active:
                raise AuthError("not logged in")
            return user_info(user)

    # ---------- sessions ----------

    async def login(self, email: str, password: str, client_ip: str) -> tuple[str, UserInfo]:
        """(session token, user) from the password ALONE. Raises AuthError (401) or TooManyAttemptsError (429).
        The web and OAuth login pages use start_login (which adds the emailed code); this is for right after an
        account was created, and for tests."""
        info = await self._check_login(email, password, client_ip)
        return await self._new_session(info.id), info

    async def start_login(self, email: str, password: str, client_ip: str) -> tuple[str, UserInfo] | CodeChallenge:
        """A login page's first step: the password. With email set up, a code goes to the account's address and
        the answer is a CodeChallenge (no session until verify_code); without, the session at once."""
        info = await self._check_login(email, password, client_ip)
        if not self._codes("login"):
            return await self._new_session(info.id), info
        return await self._new_challenge("login", info.email, {"user_id": info.id})

    async def _check_login(self, email: str, password: str, client_ip: str) -> UserInfo:
        """The password check with the guessing limits; the user, or AuthError / TooManyAttemptsError."""
        email = email.strip().lower()
        await self._check_not_blocked(email, client_ip)
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get_by_email(email)
            password_hash = user.password_hash if user is not None and user.is_active else None
            info = user_info(user) if user else None
        if not await self._verify(password_hash, password):
            await self._count_failure(email, client_ip)
            raise AuthError(WRONG)
        await self._clear_failures(email, client_ip)
        return info

    # ---------- emailed codes: login step 2, sign-up proof (9 Dec 2026) ----------

    async def start_signup(self, email: str, password: str, display_name: str | None,
                           client_ip: str) -> tuple[str, UserInfo] | CodeChallenge:
        """The web sign-up. With email set up: nothing is created yet, a code goes to the address (CodeChallenge).
        Without: the account at once, and its session (as before)."""
        if not self._codes("signup"):
            await self.register(email, password, display_name, client_ip=client_ip)
            return await self.login(email, password, client_ip)
        if not self.settings.registration_open:
            raise ForbiddenError("registration is closed: ask the admin for an account")
        await self._count_registration(client_ip)
        email = check_email(email)
        password_hash = await self.hash_password(password)        # also for a taken address: the same time
        async with self.unit_of_work() as session:
            taken = await UserRepository(session).get_by_email(email) is not None
        if taken:                       # same answer; the owner's inbox gets "you already have an account"
            return await self._new_challenge("signup", email, {"exists": True})
        return await self._new_challenge("signup", email, {"password_hash": password_hash,
                                                           "display_name": display_name})

    async def verify_code(self, challenge: str, code: str) -> tuple[str, UserInfo]:
        """Step 2: the emailed code -> the session (a login), or the new account + its session (a sign-up).

        Every guess is counted with ONE Redis INCR before the code is compared (11 Dec 2026). Before, the count
        was read, compared, then written back: many guesses sent at once all read "0 tries", so the limit only
        held for guesses sent one after another. And a right code is used up by deleting the challenge: only
        the request whose delete removed it goes on (two at once can't both log in or both create the account)."""
        key = challenge_key(challenge)
        state = await self._load_challenge(key)
        tries = await self.redis.incr(tries_key(challenge))
        if tries == 1:                                             # dies with the code, never later
            await self.redis.expire(tries_key(challenge), max(1, await self._seconds_left(key, 1)))
        left = self.settings.code_max_tries - tries
        if left < 0:                                               # this guess is over the limit: not even compared
            await self._end_challenge(challenge)
            raise AuthError("too many wrong codes: start again")
        if not hmac.compare_digest(state["code"], code_hash(challenge, code.strip())):
            if left == 0:
                await self._end_challenge(challenge)
                raise AuthError("too many wrong codes: start again")
            raise WrongCodeError(f"wrong code: {left} {'try' if left == 1 else 'tries'} left")
        if not await self._end_challenge(challenge):               # a code works once: someone else used it
            raise AuthError(EXPIRED_CODE)
        if state["purpose"] == "login":
            info = await self.get_user(state["user_id"])           # still there and active?
            return await self._new_session(info.id), info
        if state.get("exists"):                                    # never sent, so never matches: belt and braces
            raise AuthError(EXPIRED_CODE)
        async with self.unit_of_work() as session:
            users = UserRepository(session)
            if await users.get_by_email(state["email"]) is not None:          # taken while the code was on its way
                raise ConflictError("an account with this email already exists: log in instead")
            user = await users.create(state["email"], state["password_hash"], state["display_name"])
            info = user_info(user)
        return await self._new_session(info.id), info

    async def resend_code(self, challenge: str) -> CodeChallenge:
        """A new code for the same login / sign-up, at most every code_resend_seconds, code_max_sends in all."""
        key = challenge_key(challenge)
        state = await self._load_challenge(key)
        s = self.settings
        wait = int(state["sent_at"] + s.code_resend_seconds - self.clock())
        if wait > 0:
            raise TooManyAttemptsError(f"wait {wait} seconds before asking for a new code", retry_after=wait)
        if state["sends"] >= s.code_max_sends:
            await self._end_challenge(challenge)
            raise AuthError("too many codes sent for this attempt: start again")
        await self.redis.delete(tries_key(challenge))             # a new code: its own code_max_tries
        await self._send_code(challenge, state)
        return self._challenge_info(challenge, state)

    async def _new_challenge(self, purpose: str, email: str, data: dict) -> CodeChallenge:
        challenge = secrets.token_urlsafe(24)
        state = {"purpose": purpose, "email": email, "sends": 0} | data
        await self._send_code(challenge, state)
        return self._challenge_info(challenge, state)

    async def _send_code(self, challenge: str, state: dict) -> None:
        """A fresh code: stored (hashed) for code_minutes, then emailed. A failed email raises EmailError (503)."""
        code, minutes = new_code(), self.settings.code_minutes
        state.update(code=code_hash(challenge, code), sends=state["sends"] + 1, sent_at=self.clock())
        await self.redis.set(challenge_key(challenge), json.dumps(state), ex=minutes * 60)
        if state.get("exists"):
            subject, text = auth_emails.existing_account()
        elif state["purpose"] == "login":
            subject, text = auth_emails.login_code(code, minutes)
        else:
            subject, text = auth_emails.signup_code(code, minutes)
        await self.email.send(state["email"], subject, text)

    def _challenge_info(self, challenge: str, state: dict) -> CodeChallenge:
        s = self.settings
        return CodeChallenge(challenge=challenge, purpose=state["purpose"], email_hint=email_hint(state["email"]),
                             expires_in=s.code_minutes * 60, resend_after=s.code_resend_seconds)

    async def _load_challenge(self, key: str) -> dict:
        raw = await self.redis.get(key)
        if raw is None:
            raise AuthError(EXPIRED_CODE)
        return json.loads(raw)

    async def _end_challenge(self, challenge: str) -> bool:
        """Remove the challenge and its try count. True only for the caller whose delete removed it."""
        removed = await self.redis.delete(challenge_key(challenge))
        await self.redis.delete(tries_key(challenge))
        return bool(removed)

    # ---------- password reset by email (9 Dec 2026) ----------

    async def forgot_password(self, email: str, client_ip: str) -> None:
        """Email a one-time reset link if the address has an account. The caller always answers the same, and
        the email goes out after the reply, so neither the words nor the timing say whether the account exists."""
        if self.email is None:
            raise EmailError("password reset is not set up on this server: ask the admin")
        s = self.settings
        if wait := await self._limited("reset_ip", client_ip, s.reset_max_per_ip):
            raise TooManyAttemptsError(f"too many reset requests from your network: try again in {_minutes(wait)}",
                                       retry_after=wait)
        email = check_email(email)
        if await self._limited("reset_email", email, s.reset_max_per_email):
            log.info("password reset not sent: too many for this address this hour")
            return
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get_by_email(email)
            user_id = user.id if user is not None and user.is_active else None
        if user_id is None:
            return
        token, ttl = secrets.token_urlsafe(32), s.reset_link_minutes * 60
        older = await self.redis.get(f"pwreset-user:{user_id}")
        if older is not None:                                     # only the newest link works
            await self.redis.delete(older.decode() if isinstance(older, bytes) else older)
        await self.redis.set(reset_key(token), str(user_id), ex=ttl)
        await self.redis.set(f"pwreset-user:{user_id}", reset_key(token), ex=ttl)
        link = f"{s.web_base_url.rstrip('/')}/reset-password?token={token}"
        self._send_later(email, *auth_emails.reset_link(link, s.reset_link_minutes))

    async def reset_password(self, token: str, password: str, client_ip: str | None = None) -> None:
        """The link's token + a new password: set it, end every session, lift the login locks (the spread-out
        count, and the lock of the IP the reset came from: the owner's own failed tries)."""
        check_password(password)                                  # before the token is used up
        raw = await self.redis.getdel(reset_key(token))          # read + use up in ONE step: two at once can't
        if raw is None:                                           # both pass
            raise InvalidInputError(BAD_RESET_LINK)
        password_hash = await self.hash_password(password)
        async with self.unit_of_work() as session:
            user = await UserRepository(session).get(int(raw))
            if user is None or not user.is_active:
                raise InvalidInputError(BAD_RESET_LINK)
            user.password_hash = password_hash
            user_id, email = user.id, user.email
        await self.redis.delete(f"pwreset-user:{user_id}")
        await self.end_all_sessions(user_id)
        await self.redis.delete(f"login-fail:email:{email}")
        if client_ip is not None:
            await self._clear_failures(email, client_ip)

    def _send_later(self, to: str, subject: str, text: str) -> None:
        async def send():
            try:
                await self.email.send(to, subject, text)
            except EmailError:
                pass                                              # logged by the sender; the reply has gone
        task = asyncio.create_task(send())
        _background.add(task)
        task.add_done_callback(_background.discard)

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
            info = user_info(user)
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
        lock_key = f"login-lock:email-ip:{email}:{ip}"
        if await self.redis.get(lock_key) is not None:
            wait = await self._seconds_left(lock_key, s.lock_base_seconds)
            raise TooManyAttemptsError(f"too many failed logins for this account: try again in {_minutes(wait)}",
                                       retry_after=wait)
        all_key, all_max = f"login-fail:email:{email}", s.max_failures_per_email_all_ips
        if all_max and int(await self.redis.get(all_key) or 0) >= all_max:
            wait = await self._seconds_left(all_key, s.failure_window_minutes * 60)
            raise TooManyAttemptsError(f"too many failed logins for this account: try again in {_minutes(wait)}",
                                       retry_after=wait)

    async def _count_failure(self, email: str, ip: str) -> None:
        s = self.settings
        ip_key = f"login-fail:ip:{ip}"
        if await self.redis.incr(ip_key) == 1:            # the first failure starts the IP's window
            await self.redis.expire(ip_key, s.failure_window_minutes * 60)
        all_key = f"login-fail:email:{email}"                  # every IP: a fixed window, like the IP's
        if await self.redis.incr(all_key) == 1:
            await self.redis.expire(all_key, s.failure_window_minutes * 60)
        email_key = f"login-fail:email-ip:{email}:{ip}"
        failures = await self.redis.incr(email_key)
        # the count is forgotten once nobody has failed for a while (window, or the longest lock if longer)
        await self.redis.expire(email_key, max(s.failure_window_minutes, s.lock_max_minutes) * 60)
        if failures >= s.max_failures_per_email:
            lock = lock_seconds(failures - s.max_failures_per_email, s.lock_base_seconds, s.lock_max_minutes * 60)
            await self.redis.set(f"login-lock:email-ip:{email}:{ip}", "1", ex=lock)

    async def _clear_failures(self, email: str, ip: str) -> None:
        """The right password from this IP: its count and lock on the email go. The all-IP count stays: a
        guesser spreading tries over many IPs must not get a fresh window each time the owner logs in."""
        await self.redis.delete(f"login-fail:email-ip:{email}:{ip}")
        await self.redis.delete(f"login-lock:email-ip:{email}:{ip}")

    async def _seconds_left(self, key: str, default: int) -> int:
        ttl = await self.redis.ttl(key)
        return int(ttl) if ttl and ttl > 0 else default

    async def _limited(self, name: str, subject: str, per_hour: int) -> int:
        """One more attempt against `per_hour` (0 = no limit): 0 if allowed, else whole seconds to wait."""
        if not per_hour:
            return 0
        wait = await self.limiter.try_acquire(name, subject, rate=Rate(per_hour / 3600, per_hour, f"{per_hour}/h"))
        return retry_after(wait) if wait else 0

    async def _count_registration(self, ip: str) -> None:
        if wait := await self._limited("signup", ip, self.settings.register_max_per_ip):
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
