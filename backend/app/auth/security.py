"""Password hashing (Argon2) and bearer token helpers."""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy.orm import Session

from app.models.identity import ApiToken

TOKEN_TTL = timedelta(hours=24)
DEFAULT_CLIENT_KIND = "web"

_password_hasher = PasswordHasher()


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    """Hash used to keep login verification time consistent on unknown emails."""
    return _password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Verify a plaintext password against an Argon2 hash."""
    candidate_hash = password_hash or _dummy_password_hash()
    try:
        matched = _password_hasher.verify(candidate_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return bool(password_hash) and matched


def needs_password_rehash(password_hash: str) -> bool:
    """Return True if stored Argon2 parameters should be upgraded."""
    return _password_hasher.check_needs_rehash(password_hash)


def generate_token() -> str:
    """Generate a high-entropy URL-safe bearer token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw bearer token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_api_token(
    db: Session,
    user_id: uuid.UUID,
    client_kind: str = DEFAULT_CLIENT_KIND,
) -> tuple[str, datetime]:
    """Create and stage an ApiToken row storing only the token SHA-256 hash."""
    raw_token = generate_token()
    expires_at = datetime.now(timezone.utc) + TOKEN_TTL
    token_row = ApiToken(
        id=uuid.uuid4(),
        user_id=user_id,
        token_hash=hash_token(raw_token),
        client_kind=client_kind,
        expires_at=expires_at,
    )
    db.add(token_row)
    return raw_token, expires_at
