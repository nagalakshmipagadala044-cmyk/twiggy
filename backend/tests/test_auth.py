"""Integration tests for register, login, bearer tokens, and /api/me.

Reads TEST_DATABASE_URL from the environment and skips all tests if unset.
Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import get_db
from app.main import app
from app.models.identity import ApiToken, User

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set",
)


def _assert_error_envelope(response_json: dict) -> dict:
    assert "error" in response_json
    err = response_json["error"]
    assert set(err.keys()) == {"code", "message", "details"}
    return err


@pytest.fixture(scope="module")
def db_session_factory() -> Iterator[sessionmaker[Session]]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def client(db_session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Session]:
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def cleanup_users(
    db_session_factory: sessionmaker[Session],
) -> Iterator[list[uuid.UUID]]:
    user_ids: list[uuid.UUID] = []
    try:
        yield user_ids
    finally:
        if user_ids:
            with db_session_factory() as db:
                db.execute(delete(User).where(User.id.in_(user_ids)))
                db.commit()


def _unique_email() -> str:
    return f"AuthTest-{uuid.uuid4().hex}@Example.COM"


def test_register_normalizes_email_and_hashes_password_and_token(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    raw_email = _unique_email()
    password = "correct-horse-battery"

    before = datetime.now(timezone.utc)
    resp = client.post(
        "/api/auth/register",
        json={"email": raw_email, "password": password},
    )
    after = datetime.now(timezone.utc)

    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    raw_token = body["access_token"]
    assert raw_token
    expected_email = raw_email.lower()
    assert body["user"]["email"] == expected_email
    user_id = uuid.UUID(body["user"]["id"])
    cleanup_users.append(user_id)

    with db_session_factory() as db:
        user = db.get(User, user_id)
        assert user is not None
        assert user.email == expected_email
        assert user.password_hash is not None
        assert user.password_hash != password
        assert user.password_hash.startswith("$argon2")

        tokens = db.scalars(
            select(ApiToken).where(ApiToken.user_id == user_id)
        ).all()
        assert len(tokens) == 1
        token_row = tokens[0]
        assert token_row.token_hash != raw_token
        assert token_row.token_hash == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        assert token_row.client_kind == "web"

        expires_at = token_row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        assert before + timedelta(hours=23, minutes=55) <= expires_at <= after + timedelta(hours=24, minutes=5)


def test_register_duplicate_email_returns_409(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    email = _unique_email()
    first = client.post(
        "/api/auth/register",
        json={"email": email, "password": "strong-password-1"},
    )
    assert first.status_code == 201
    cleanup_users.append(uuid.UUID(first.json()["user"]["id"]))

    dup = client.post(
        "/api/auth/register",
        json={"email": email.lower(), "password": "strong-password-2"},
    )
    assert dup.status_code == 409
    err = _assert_error_envelope(dup.json())
    assert err["code"] == "email_exists"


def test_register_short_password_uses_error_envelope_without_echoing_password(
    client: TestClient,
) -> None:
    short_pw = "tiny"
    resp = client.post(
        "/api/auth/register",
        json={"email": _unique_email(), "password": short_pw},
    )
    assert resp.status_code == 422
    err = _assert_error_envelope(resp.json())
    assert err["code"] == "validation_error"
    assert short_pw not in resp.text


def test_login_success_issues_new_token(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    email = _unique_email()
    password = "my-secret-passphrase"
    reg = client.post(
        "/api/auth/register",
        json={"email": email, "password": password},
    )
    assert reg.status_code == 201
    reg_token = reg.json()["access_token"]
    user_id = uuid.UUID(reg.json()["user"]["id"])
    cleanup_users.append(user_id)

    login = client.post(
        "/api/auth/login",
        json={"email": email.lower(), "password": password},
    )
    assert login.status_code == 200
    login_body = login.json()
    assert login_body["token_type"] == "bearer"
    assert login_body["access_token"] != reg_token
    assert login_body["user"]["id"] == str(user_id)
    assert login_body["user"]["email"] == email.lower()

    with db_session_factory() as db:
        tokens = db.scalars(
            select(ApiToken).where(ApiToken.user_id == user_id)
        ).all()
        assert len(tokens) == 2


def test_login_wrong_password_matches_unknown_email_error(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    email = _unique_email()
    reg = client.post(
        "/api/auth/register",
        json={"email": email, "password": "right-password-123"},
    )
    assert reg.status_code == 201
    cleanup_users.append(uuid.UUID(reg.json()["user"]["id"]))

    wrong_pw = client.post(
        "/api/auth/login",
        json={"email": email, "password": "wrong-password-123"},
    )
    unknown = client.post(
        "/api/auth/login",
        json={"email": _unique_email(), "password": "wrong-password-123"},
    )

    assert wrong_pw.status_code == 401
    assert unknown.status_code == 401
    _assert_error_envelope(wrong_pw.json())
    assert wrong_pw.json() == unknown.json()


def test_me_without_token_returns_401(client: TestClient) -> None:
    missing = client.get("/api/me")
    assert missing.status_code == 401
    _assert_error_envelope(missing.json())

    malformed = client.get("/api/me", headers={"Authorization": "Basic abc"})
    assert malformed.status_code == 401
    _assert_error_envelope(malformed.json())

    invalid = client.get(
        "/api/me",
        headers={"Authorization": f"Bearer {secrets.token_urlsafe(32)}"},
    )
    assert invalid.status_code == 401
    _assert_error_envelope(invalid.json())


def test_me_with_valid_token_returns_user(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    email = _unique_email()
    reg = client.post(
        "/api/auth/register",
        json={"email": email, "password": "valid-password-123"},
    )
    assert reg.status_code == 201
    reg_body = reg.json()
    cleanup_users.append(uuid.UUID(reg_body["user"]["id"]))

    me = client.get(
        "/api/me",
        headers={"Authorization": f"Bearer {reg_body['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json() == {
        "id": reg_body["user"]["id"],
        "email": email.lower(),
    }


def test_me_with_expired_token_returns_401(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    email = _unique_email()
    reg = client.post(
        "/api/auth/register",
        json={"email": email, "password": "valid-password-123"},
    )
    assert reg.status_code == 201
    user_id = uuid.UUID(reg.json()["user"]["id"])
    cleanup_users.append(user_id)

    expired_raw_token = secrets.token_urlsafe(32)
    with db_session_factory() as db:
        db.add(
            ApiToken(
                id=uuid.uuid4(),
                user_id=user_id,
                token_hash=hashlib.sha256(expired_raw_token.encode("utf-8")).hexdigest(),
                client_kind="web",
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
        )
        db.commit()

    resp = client.get(
        "/api/me",
        headers={"Authorization": f"Bearer {expired_raw_token}"},
    )
    assert resp.status_code == 401
    err = _assert_error_envelope(resp.json())
    assert err["code"] == "token_expired"
