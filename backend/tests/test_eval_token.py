"""Integration tests for POST /api/eval/token.

Reads TEST_DATABASE_URL from the environment and skips all tests if unset.
Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db.session import get_db
from app.eval_tokens import EVAL_RATE_LIMIT_MAX_REQUESTS, eval_rate_limiter
from app.main import app
from app.models.identity import ApiToken, User, UserAllergen, UserProfile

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

    eval_rate_limiter.reset()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        eval_token_enabled=True,
    )
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_settings, None)
        eval_rate_limiter.reset()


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


def test_eval_token_creates_fresh_user_profile_and_hashed_token(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    payload = {
        "diet": "veg",
        "allergens": ["peanut", "peanuts", "nuts", "tree_nut", "milk", "dairy", "eggs", "egg"],
        "city": "bengaluru",
        "budget": 500,
    }

    before = datetime.now(timezone.utc)
    resp1 = client.post("/api/eval/token", json=payload)
    after = datetime.now(timezone.utc)
    resp2 = client.post("/api/eval/token", json=payload)

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    token1 = resp1.json()["token"]
    token2 = resp2.json()["token"]
    assert set(resp1.json().keys()) == {"token"}
    assert token1 and token2 and token1 != token2

    headers1 = {"Authorization": f"Bearer {token1}"}
    headers2 = {"Authorization": f"Bearer {token2}"}

    me1 = client.get("/api/me", headers=headers1)
    me2 = client.get("/api/me", headers=headers2)
    assert me1.status_code == 200
    assert me2.status_code == 200
    user1_id = uuid.UUID(me1.json()["id"])
    user2_id = uuid.UUID(me2.json()["id"])
    cleanup_users.extend([user1_id, user2_id])
    assert user1_id != user2_id
    assert me1.json()["email"] is None

    profile1 = client.get("/api/me/profile", headers=headers1)
    assert profile1.status_code == 200
    assert profile1.json() == {
        "diet": "veg",
        "allergens": ["dairy", "egg", "peanut", "tree_nut"],
        "city": "Bengaluru",
        "budget": 500,
    }

    # Verify DB fields: is_eval, no password, budget in paise, SHA-256 token only
    with db_session_factory() as db:
        user = db.get(User, user1_id)
        assert user is not None
        assert user.is_eval is True
        assert user.email is None
        assert user.password_hash is None

        profile = db.get(UserProfile, user1_id)
        assert profile is not None
        assert profile.budget_paise == 50000

        stored_allergens = set(
            db.scalars(
                select(UserAllergen.allergen).where(UserAllergen.user_id == user1_id)
            ).all()
        )
        assert stored_allergens == {"dairy", "egg", "peanut", "tree_nut"}

        token_row = db.scalar(
            select(ApiToken).where(ApiToken.user_id == user1_id)
        )
        assert token_row is not None
        assert token_row.client_kind == "eval"
        assert token_row.token_hash != token1
        assert token_row.token_hash == hashlib.sha256(token1.encode("utf-8")).hexdigest()
        expires_at = token_row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        assert before + timedelta(hours=23, minutes=55) <= expires_at <= after + timedelta(hours=24, minutes=5)

    # Confirm PUT /api/me/profile reuses the same allergen alias map
    updated = client.put(
        "/api/me/profile",
        headers=headers1,
        json={"diet": "eggetarian", "allergens": ["milk", "peanuts"], "city": "Mumbai", "budget": 350},
    )
    assert updated.status_code == 200
    assert updated.json()["allergens"] == ["dairy", "peanut"]


def test_eval_token_normalizes_city_diet_and_whole_float_budget(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    cases = [
        ("hyderabad", "Hyderabad", "Veg", "veg", 500.0, 50000),
        (" PUNE ", "Pune", "veg", "veg", 500, 50000),
        ("Bangalore", "Bengaluru", " Veg ", "veg", None, None),
    ]
    for raw_city, expected_city, raw_diet, expected_diet, raw_budget, expected_paise in cases:
        resp = client.post(
            "/api/eval/token",
            json={
                "diet": raw_diet,
                "allergens": ["peanut", "peanuts"],
                "city": raw_city,
                "budget": raw_budget,
            },
        )
        assert resp.status_code == 200, (raw_city, resp.text)
        headers = {"Authorization": f"Bearer {resp.json()['token']}"}
        user_id = uuid.UUID(client.get("/api/me", headers=headers).json()["id"])
        cleanup_users.append(user_id)

        profile = client.get("/api/me/profile", headers=headers)
        assert profile.status_code == 200
        assert profile.json() == {
            "diet": expected_diet,
            "allergens": ["peanut"],
            "city": expected_city,
            "budget": int(raw_budget) if raw_budget is not None else None,
        }
        with db_session_factory() as db:
            stored = db.get(UserProfile, user_id)
            assert stored is not None
            assert stored.city == expected_city
            assert stored.diet == expected_diet
            assert stored.budget_paise == expected_paise


def test_eval_token_invalid_fields_return_422(client: TestClient) -> None:
    bad_payloads = [
        {"diet": "vegan", "allergens": [], "city": "Bengaluru", "budget": 500},
        {"diet": "egg", "allergens": [], "city": "Bengaluru", "budget": 500},
        {"diet": "veg", "allergens": ["sesame"], "city": "Bengaluru", "budget": 500},
        {"diet": "veg", "allergens": [], "city": "Kolkata", "budget": 500},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500.5},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": True},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 0},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": -100.0},
    ]
    for payload in bad_payloads:
        resp = client.post("/api/eval/token", json=payload)
        assert resp.status_code == 422
        assert _assert_error_envelope(resp.json())["code"] == "validation_error"


def test_eval_token_disabled_returns_404(client: TestClient) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        eval_token_enabled=False,
    )
    resp = client.post(
        "/api/eval/token",
        json={"diet": "invalid", "allergens": ["sesame"], "city": "Kolkata"},
    )
    assert resp.status_code == 404
    assert _assert_error_envelope(resp.json())["code"] == "not_found"


def test_eval_users_are_isolated(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    r1 = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 400},
    )
    r2 = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": ["egg"], "city": "Delhi", "budget": 600},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    h1 = {"Authorization": f"Bearer {r1.json()['token']}"}
    h2 = {"Authorization": f"Bearer {r2.json()['token']}"}

    cleanup_users.append(uuid.UUID(client.get("/api/me", headers=h1).json()["id"]))
    cleanup_users.append(uuid.UUID(client.get("/api/me", headers=h2).json()["id"]))

    addr = client.post(
        "/api/me/addresses",
        headers=h1,
        json={"city": "Pune", "lat": 18.5204, "lng": 73.8567, "is_default": True},
    )
    assert addr.status_code == 201
    addr_id = addr.json()["id"]

    assert client.get("/api/me/addresses", headers=h2).json() == []
    del_resp = client.delete(f"/api/me/addresses/{addr_id}", headers=h2)
    assert del_resp.status_code == 404
    assert _assert_error_envelope(del_resp.json())["code"] == "address_not_found"


def test_eval_token_rate_limit_returns_429(client: TestClient) -> None:
    assert EVAL_RATE_LIMIT_MAX_REQUESTS == 120
    # Invalid payloads still consume the rate-limit window without DB writes.
    for _ in range(EVAL_RATE_LIMIT_MAX_REQUESTS):
        resp = client.post("/api/eval/token", json={"diet": "bad"})
        assert resp.status_code == 422

    limited = client.post("/api/eval/token", json={"diet": "bad"})
    assert limited.status_code == 429
    assert _assert_error_envelope(limited.json())["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1
