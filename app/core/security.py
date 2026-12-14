"""Cryptographic primitives, password hashing (Argon2id + bcrypt fallback), JWT, and rate limiting."""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from threading import Lock
import time
from typing import Any, Union
import uuid

from argon2 import PasswordHasher, Type as Argon2Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import bcrypt
from jose import JWTError, jwt

from app.core.config import settings
from app.core.constants import (
    COMMON_WEAK_PASSWORDS,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    TOKEN_TYPE_ACCESS,
)

MAX_BCRYPT_PASSWORD_BYTES = 72

_argon2_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Argon2Type.ID,
)


def validate_password_strength(password: str) -> str:
    """Validate strong password requirements and return the password unchanged."""
    if not password or not password.strip():
        raise ValueError("Password cannot be empty.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password cannot exceed {MAX_PASSWORD_LENGTH} characters.")
    if password.strip().lower() in COMMON_WEAK_PASSWORDS:
        raise ValueError("Password is too common. Please choose a stronger password.")
    if not re.search(r"[A-Z]", password):
        raise ValueError("Password must include at least one uppercase letter.")
    if not re.search(r"[a-z]", password):
        raise ValueError("Password must include at least one lowercase letter.")
    if not re.search(r"[0-9]", password):
        raise ValueError("Password must include at least one number.")
    return password


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against an Argon2id or legacy bcrypt hash."""
    if not plain_password or not hashed_password:
        return False

    if hashed_password.startswith("$argon2"):
        try:
            return _argon2_hasher.verify(hashed_password, plain_password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    # Legacy bcrypt support so existing users can log in and upgrade seamlessly
    if hashed_password.startswith(("$2a$", "$2b$", "$2y$")):
        pw_bytes = plain_password.encode("utf-8")
        if len(pw_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
            return False
        try:
            return bcrypt.checkpw(pw_bytes, hashed_password.encode("utf-8"))
        except ValueError:
            return False

    return False


def needs_password_rehash(hashed_password: str) -> bool:
    """Return True if stored hash is legacy bcrypt or uses outdated Argon2id params."""
    if not hashed_password:
        return True
    if not hashed_password.startswith("$argon2id$"):
        return True
    try:
        return _argon2_hasher.check_needs_rehash(hashed_password)
    except InvalidHashError:
        return True


def get_password_hash(password: str) -> str:
    """Hash a password using Argon2id."""
    return _argon2_hasher.hash(password)


def create_access_token(
    subject: Union[str, Any],
    expires_delta: timedelta | None = None,
    *,
    token_version: int = 0,
    role: str = "user",
) -> str:
    """Create a short-lived signed JWT access token with session version and JTI."""
    now = datetime.now(timezone.utc)
    expire = now + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode = {
        "exp": expire,
        "iat": now,
        "sub": str(subject),
        "type": TOKEN_TYPE_ACCESS,
        "ver": int(token_version),
        "role": str(role),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """Decode and validate an access JWT, returning claims or None."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return None
    if payload.get("type") not in (None, TOKEN_TYPE_ACCESS):
        return None
    if payload.get("sub") is None:
        return None
    return payload


def create_opaque_token(num_bytes: int = 32) -> str:
    """Generate a cryptographically random URL-safe token."""
    return secrets.token_urlsafe(num_bytes)


def hash_token(token: str) -> str:
    """Compute an HMAC-SHA256 digest using SECRET_KEY for DB storage."""
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_password_reset_token() -> str:
    return create_opaque_token(32)


def get_password_reset_token_hash(token: str) -> str:
    return hash_token(token)


def create_refresh_token() -> str:
    return create_opaque_token(48)


def get_refresh_token_hash(token: str) -> str:
    return hash_token(token)


def create_email_verification_token() -> str:
    return create_opaque_token(32)


def get_email_verification_token_hash(token: str) -> str:
    return hash_token(token)


class InMemoryRateLimiter:
    """Thread-safe sliding-window rate limiter."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Record an event if under limit. Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - max(1, window_seconds)
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(q[0] + window_seconds - now) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class BruteForceProtector:
    """Track consecutive login failures per account/IP and enforce temporary lockouts."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def is_locked(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(key)
            if until is None:
                return False, 0
            if now >= until:
                self._locked_until.pop(key, None)
                self._failures.pop(key, None)
                return False, 0
            return True, max(1, int(until - now) + 1)

    def record_failure(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        max_attempts = max(1, settings.LOGIN_MAX_FAILED_ATTEMPTS)
        lockout_seconds = max(10, settings.LOGIN_LOCKOUT_SECONDS)
        cutoff = now - lockout_seconds
        with self._lock:
            q = self._failures[key]
            while q and q[0] <= cutoff:
                q.popleft()
            q.append(now)
            if len(q) >= max_attempts:
                until = now + lockout_seconds
                self._locked_until[key] = until
                return True, lockout_seconds
            return False, 0

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


rate_limiter = InMemoryRateLimiter()
brute_force_protector = BruteForceProtector()
