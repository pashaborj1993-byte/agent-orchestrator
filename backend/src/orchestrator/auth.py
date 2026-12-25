"""Accounts and sign-in.

Passwords are stored as salted scrypt hashes. Signing in creates a random token; the browser
keeps it in an HttpOnly cookie that scripts can't read and other sites can't send
(SameSite=Strict), and the database keeps only its hash. Signing out deletes it.
"""

import asyncio
import hashlib
import hmac
import secrets
import time
import uuid
from base64 import b64decode, b64encode
from datetime import UTC, datetime, timedelta
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from orchestrator.store.models import LoginSession, Task, User

# OWASP's scrypt setting for 32 MB of memory per hash.
_N, _R, _P = 2**15, 8, 3

# How long an API process may trust a session it has just looked up. Signing out works at once
# in the process that handles it; another process, or an operator's change, takes this long.
SESSION_CACHE_S = 5
_SESSION_CACHE_MAX = 10_000


class AuthError(Exception):
    pass


class EmailTakenError(Exception):
    pass


class RateLimitedError(Exception):
    def __init__(self, retry_after_s: int) -> None:
        self.retry_after_s = retry_after_s
        super().__init__("Too many attempts. Try again later.")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _N, _R, _P)
    return f"scrypt${_N}${_R}${_P}${b64encode(salt).decode()}${b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    actual = _scrypt(password, b64decode(salt), int(n), int(r), int(p))
    return hmac.compare_digest(actual, b64decode(digest))


# Checked when the email is unknown, so the response time doesn't reveal who has an account.
_DUMMY_HASH = hash_password(secrets.token_hex(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_s: int) -> None:
        """Count one attempt. Raises RateLimitedError when over the limit."""
        ...


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, key: str, limit: int, window_s: int) -> None:
        # Hashed so that emails and addresses don't sit in Redis in clear text.
        name = "rate:" + hashlib.sha256(key.encode()).hexdigest()
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(name, 0, ex=window_s, nx=True)
            pipe.incr(name)
            pipe.ttl(name)
            _, count, ttl = await pipe.execute()
        if count > limit:
            raise RateLimitedError(max(int(ttl), 1))


class Accounts:
    def __init__(self, engine: AsyncEngine, limiter: RateLimiter, session_days: int) -> None:
        self._session = async_sessionmaker(engine, expire_on_commit=False)
        self._limiter = limiter
        self._lifetime = timedelta(days=session_days)
        self._seen: dict[str, tuple[float, User]] = {}  # token hash -> (trusted until, user)

    async def create(self, email: str, password: str) -> User:
        user = User(
            email=email.lower(), password_hash=await asyncio.to_thread(hash_password, password)
        )
        try:
            async with self._session() as s, s.begin():
                s.add(user)
        except IntegrityError as exc:
            raise EmailTakenError from exc
        return user

    async def count_sign_up(self, ip: str) -> None:
        """Also called for a wrong sign-up code, so codes can't be guessed quickly."""
        await self._limiter.hit(f"signup:{ip}", limit=10, window_s=3600)

    async def sign_up(self, email: str, password: str, ip: str) -> User:
        await self.count_sign_up(ip)
        return await self.create(email, password)

    async def sign_in(self, email: str, password: str, ip: str) -> str:
        """Returns a new session token."""
        email = email.lower()
        await self._limiter.hit(f"login-ip:{ip}", limit=50, window_s=900)
        await self._limiter.hit(f"login:{ip}:{email}", limit=10, window_s=900)
        # Guessing one account's password from many addresses.
        await self._limiter.hit(f"login-email:{email}", limit=100, window_s=900)
        async with self._session() as s:
            user = await s.scalar(select(User).where(User.email == email))
        ok = await asyncio.to_thread(
            verify_password, password, user.password_hash if user else _DUMMY_HASH
        )
        if not ok or user is None or user.disabled:
            raise AuthError("Wrong email or password.")
        return await self.start_session(user.id)

    async def start_session(self, user_id: uuid.UUID) -> str:
        token, now = secrets.token_urlsafe(32), datetime.now(UTC)
        async with self._session() as s, s.begin():
            await s.execute(delete(LoginSession).where(LoginSession.expires_at < now))
            s.add(
                LoginSession(
                    token_hash=_token_hash(token), user_id=user_id, expires_at=now + self._lifetime
                )
            )
        return token

    async def user_for(self, token: str) -> User | None:
        if not token:
            return None
        key = _token_hash(token)
        until, seen = self._seen.get(key, (0.0, None))
        if time.monotonic() < until:
            return seen
        stmt = (
            select(User)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(
                LoginSession.token_hash == key,
                LoginSession.expires_at > datetime.now(UTC),
                User.disabled.is_(False),
            )
        )
        async with self._session() as s:
            user = await s.scalar(stmt)
        self._seen.pop(key, None)
        if user is not None:
            if len(self._seen) >= _SESSION_CACHE_MAX:
                self._seen.clear()
            self._seen[key] = (time.monotonic() + SESSION_CACHE_S, user)
        return user

    async def sign_out(self, token: str) -> None:
        async with self._session() as s, s.begin():
            await s.execute(
                delete(LoginSession).where(LoginSession.token_hash == _token_hash(token))
            )
        self._seen.pop(_token_hash(token), None)

    # -- used by the command line (cli.py) ---------------------------------------------

    async def by_email(self, email: str) -> User:
        async with self._session() as s:
            user = await s.scalar(select(User).where(User.email == email.lower()))
        if user is None:
            raise AuthError(f"no account for {email}")
        return user

    async def set_password(self, email: str, password: str) -> None:
        """Also signs the user out everywhere."""
        user = await self.by_email(email)
        hashed = await asyncio.to_thread(hash_password, password)
        async with self._session() as s, s.begin():
            await s.execute(update(User).where(User.id == user.id).values(password_hash=hashed))
            await s.execute(delete(LoginSession).where(LoginSession.user_id == user.id))

    async def set_disabled(self, email: str, disabled: bool) -> None:
        user = await self.by_email(email)
        async with self._session() as s, s.begin():
            await s.execute(update(User).where(User.id == user.id).values(disabled=disabled))

    async def set_budget(self, email: str, micros: int | None) -> None:
        user = await self.by_email(email)
        async with self._session() as s, s.begin():
            await s.execute(update(User).where(User.id == user.id).values(budget_micros=micros))

    async def adopt_tasks(self, email: str) -> int:
        """Give this user the tasks created before accounts existed."""
        user = await self.by_email(email)
        async with self._session() as s, s.begin():
            res = await s.scalars(
                update(Task)
                .where(Task.user_id.is_(None))
                .values(user_id=user.id)
                .returning(Task.id)
            )
            return len(res.all())
