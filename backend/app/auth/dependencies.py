"""FastAPI dependencies for bearer-token authentication."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, Header, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import hash_token
from app.db.session import get_db
from app.errors import AppError
from app.models.identity import ApiToken, User


def _unauthorized(code: str, message: str) -> AppError:
    return AppError(
        status_code=status.HTTP_401_UNAUTHORIZED,
        code=code,
        message=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise _unauthorized("missing_token", "Authentication required")
    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise _unauthorized("invalid_token", "Invalid authorization header")
    return parts[1]


@dataclass(frozen=True)
class AuthContext:
    user: User
    client_kind: str


def get_auth_context(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Resolve authenticated user and token client_kind from Authorization: Bearer."""
    raw_token = _extract_bearer_token(authorization)
    token_digest = hash_token(raw_token)

    row = db.execute(
        select(ApiToken, User)
        .join(User, ApiToken.user_id == User.id)
        .where(ApiToken.token_hash == token_digest)
    ).first()
    if row is None:
        raise _unauthorized("invalid_token", "Invalid or expired token")

    token_row, user = row
    expires_at = token_row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        raise _unauthorized("token_expired", "Invalid or expired token")

    return AuthContext(user=user, client_kind=token_row.client_kind)


def get_current_user(auth: AuthContext = Depends(get_auth_context)) -> User:
    """Return the authenticated user resolved from Authorization: Bearer."""
    return auth.user
