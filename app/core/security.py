"""Passwords, login tokens and invitation tokens.

- Passwords: Argon2id (slow by design, salted). Unknown emails are checked against a dummy
  hash too, so response time doesn't reveal which emails have accounts.
- Login: a signed JWT (HS256) holding only the user id and an expiry.
- Invitations: an HMAC of the request id and a per-approval version. Only its SHA-256 is
  stored, so a database leak can't be used to register; a new approval revokes old links.
"""

import hashlib
import hmac
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import Settings
from app.core.errors import NotAuthenticatedError

JWT_ALGORITHM = "HS256"
_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-real-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-ish time: also does the work when there is no user (hash is None)."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: uuid.UUID, settings: Settings) -> tuple[str, int]:
    """Returns (token, lifetime in seconds)."""
    lifetime = timedelta(minutes=settings.access_token_expire_minutes)
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "iat": now, "exp": now + lifetime}
    secret = settings.jwt_secret.get_secret_value()
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM), int(lifetime.total_seconds())


def decode_access_token(token: str, settings: Settings) -> uuid.UUID:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        return uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, ValueError) as exc:
        raise NotAuthenticatedError("Your session has expired. Please sign in again.") from exc


def invitation_token(request_id: uuid.UUID, token_version: uuid.UUID, settings: Settings) -> str:
    """Re-derivable, so neither the database nor a retry needs to keep the plain token."""
    message = f"access-invitation:{request_id}:{token_version}".encode()
    key = settings.jwt_secret.get_secret_value().encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    return email.strip().lower()
