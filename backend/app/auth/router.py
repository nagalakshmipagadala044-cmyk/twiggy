"""Authentication and current-user API routes."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.auth.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.auth.security import (
    DEFAULT_CLIENT_KIND,
    create_api_token,
    hash_password,
    needs_password_rehash,
    verify_password,
)
from app.db.session import get_db
from app.errors import AppError
from app.models.identity import User

router = APIRouter(prefix="/api", tags=["auth"])


@router.post(
    "/auth/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Register a user with a lowercase unique email and return a bearer token."""
    existing = db.scalar(select(User.id).where(User.email == payload.email))
    if existing is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="email_exists",
            message="An account with this email already exists",
        )

    user = User(
        id=uuid.uuid4(),
        email=payload.email,
        password_hash=hash_password(payload.password),
        is_eval=False,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="email_exists",
            message="An account with this email already exists",
        ) from None

    raw_token, expires_at = create_api_token(
        db,
        user_id=user.id,
        client_kind=DEFAULT_CLIENT_KIND,
    )
    user_response = UserResponse.model_validate(user)
    db.commit()

    return TokenResponse(
        access_token=raw_token,
        expires_at=expires_at,
        user=user_response,
    )


@router.post("/auth/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Authenticate an existing user and issue a new bearer token."""
    user = db.scalar(select(User).where(User.email == payload.email))
    if not verify_password(user.password_hash if user else None, payload.password):
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="invalid_credentials",
            message="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    assert user is not None
    if user.password_hash and needs_password_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)

    raw_token, expires_at = create_api_token(
        db,
        user_id=user.id,
        client_kind=DEFAULT_CLIENT_KIND,
    )
    user_response = UserResponse.model_validate(user)
    db.commit()

    return TokenResponse(
        access_token=raw_token,
        expires_at=expires_at,
        user=user_response,
    )


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return the authenticated user's id and email."""
    return UserResponse.model_validate(current_user)
