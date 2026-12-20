"""Authentication: argon2id password hashing, short-lived JWT access tokens, rotating
opaque refresh tokens with reuse detection, and org membership on signup.

See docs/adr/0002-auth-design.md for the cookie/CSRF design that the gateway layers on top.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db.models import Membership, Org, RefreshToken, User, new_id, utcnow
from app.db.session import Database
from app.domain.models import Role
from app.errors import BadRequest, Conflict, Unauthorized
from app.services import audit

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
MIN_PASSWORD_LEN = 10


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    csrf_token: str
    access_expires_in: int


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    # SQLite returns naive datetimes even for timezone=True columns.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class AuthService:
    def __init__(self, db: Database, settings: Settings, hasher: PasswordHasher | None = None) -> None:
        self._db = db
        self._s = settings
        self._hasher = hasher or PasswordHasher()  # argon2id with library defaults
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    # ------------------------------------------------------------------ accounts

    async def signup(self, email: str, password: str, org_name: str | None = None) -> User:
        email = email.strip().lower()
        if not _EMAIL_RE.match(email):
            raise BadRequest("enter a valid email address")
        if len(password) < MIN_PASSWORD_LEN:
            raise BadRequest(f"password must be at least {MIN_PASSWORD_LEN} characters")
        # argon2 is deliberately slow; keep it off the event loop.
        pw_hash = await asyncio.to_thread(self._hasher.hash, password)
        user = User(id=new_id(), email=email, password_hash=pw_hash)
        org = Org(id=new_id(), name=(org_name or f"{email.split('@')[0]}'s workspace")[:200], plan_id="free")
        try:
            async with self._db.session() as s, s.begin():
                s.add_all([user, org])
                await s.flush()
                s.add(Membership(org_id=org.id, user_id=user.id, role=Role.owner.value))
                audit.record(s, "auth.signup", org_id=org.id, actor_user_id=user.id,
                             target_type="user", target_id=user.id)
        except IntegrityError:
            raise Conflict("an account with this email already exists") from None
        return user

    async def authenticate(self, email: str, password: str) -> User:
        email = email.strip().lower()
        async with self._db.session() as s:
            user = await s.scalar(select(User).where(User.email == email))
        if user is None:
            # Burn the same argon2 work so response time does not reveal which emails exist.
            with contextlib.suppress(VerificationError):
                await asyncio.to_thread(self._hasher.verify, self._dummy_hash, password)
            raise Unauthorized("invalid email or password")
        try:
            await asyncio.to_thread(self._hasher.verify, user.password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            raise Unauthorized("invalid email or password") from None
        if self._hasher.check_needs_rehash(user.password_hash):
            async with self._db.session() as s, s.begin():
                await s.execute(update(User).where(User.id == user.id)
                                .values(password_hash=self._hasher.hash(password)))
        return user

    # ------------------------------------------------------------------ tokens

    def create_access_token(self, user_id: str) -> str:
        now = datetime.now(UTC)
        claims = {
            "sub": user_id,
            "iss": self._s.jwt_issuer,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=self._s.access_token_ttl_s)).timestamp()),
            "typ": "access",
            "jti": secrets.token_hex(8),
        }
        return jwt.encode(claims, self._s.jwt_secret, algorithm="HS256")

    def decode_access_token(self, token: str) -> dict[str, Any]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token, self._s.jwt_secret, algorithms=["HS256"], issuer=self._s.jwt_issuer,
                options={"require": ["exp", "iat", "sub", "iss"]},
            )
        except jwt.ExpiredSignatureError:
            raise Unauthorized("access token expired", details={"reason": "expired"}) from None
        except jwt.InvalidTokenError:
            raise Unauthorized("invalid access token") from None
        if claims.get("typ") != "access":
            raise Unauthorized("invalid access token")
        return claims

    async def issue_tokens(self, user_id: str, family_id: str | None = None) -> TokenPair:
        raw = secrets.token_urlsafe(32)
        async with self._db.session() as s, s.begin():
            s.add(RefreshToken(
                user_id=user_id, token_hash=_hash_token(raw), family_id=family_id or new_id(),
                expires_at=utcnow() + timedelta(seconds=self._s.refresh_token_ttl_s),
            ))
        return TokenPair(self.create_access_token(user_id), raw, secrets.token_urlsafe(24),
                         self._s.access_token_ttl_s)

    async def rotate_refresh_token(self, raw: str) -> tuple[str, TokenPair]:
        """Exchange a refresh token for a new pair. Presenting an already-rotated token is
        treated as theft: the whole token family is revoked and the caller must log in."""
        h = _hash_token(raw)
        async with self._db.session() as s, s.begin():
            rt = await s.scalar(select(RefreshToken).where(RefreshToken.token_hash == h))
            if rt is None:
                raise Unauthorized("invalid refresh token")
            if rt.revoked_at is not None:
                await s.execute(update(RefreshToken).where(RefreshToken.family_id == rt.family_id,
                                                           RefreshToken.revoked_at.is_(None))
                                .values(revoked_at=utcnow()))
                audit.record(s, "auth.refresh_reuse_detected", org_id=None, actor_user_id=rt.user_id,
                             target_type="token_family", target_id=rt.family_id)
                reused = True
            else:
                reused = False
                if _aware(rt.expires_at) < utcnow():
                    raise Unauthorized("refresh token expired")
                # Conditional update: of two concurrent refreshes with the same token, one wins.
                res = await s.execute(update(RefreshToken)
                                      .where(RefreshToken.id == rt.id, RefreshToken.revoked_at.is_(None))
                                      .values(revoked_at=utcnow()))
                if getattr(res, "rowcount", 0) != 1:
                    raise Unauthorized("refresh token already used")
            user_id, family = rt.user_id, rt.family_id
        if reused:
            raise Unauthorized("refresh token reuse detected; please sign in again")
        return user_id, await self.issue_tokens(user_id, family_id=family)

    async def revoke_refresh_token(self, raw: str) -> None:
        h = _hash_token(raw)
        async with self._db.session() as s, s.begin():
            rt = await s.scalar(select(RefreshToken).where(RefreshToken.token_hash == h))
            if rt is not None:
                await s.execute(update(RefreshToken).where(RefreshToken.family_id == rt.family_id,
                                                           RefreshToken.revoked_at.is_(None))
                                .values(revoked_at=utcnow()))
