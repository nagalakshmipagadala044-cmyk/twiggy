"""Integration tests for user profile and address endpoints.

Reads TEST_DATABASE_URL from the environment and skips all tests if unset.
Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import get_db
from app.main import app
from app.models.identity import Address, User, UserAllergen, UserProfile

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


def _register_user(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> tuple[uuid.UUID, dict[str, str]]:
    email = f"profile-test-{uuid.uuid4().hex}@example.com"
    resp = client.post(
        "/api/auth/register",
        json={"email": email, "password": "strong-password-123"},
    )
    assert resp.status_code == 201
    body = resp.json()
    user_id = uuid.UUID(body["user"]["id"])
    cleanup_users.append(user_id)
    return user_id, {"Authorization": f"Bearer {body['access_token']}"}


def test_profile_and_addresses_require_token(client: TestClient) -> None:
    random_id = uuid.uuid4()
    responses = [
        client.get("/api/me/profile"),
        client.put(
            "/api/me/profile",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 400},
        ),
        client.get("/api/me/addresses"),
        client.post(
            "/api/me/addresses",
            json={"city": "Bengaluru", "lat": 12.9716, "lng": 77.5946, "is_default": True},
        ),
        client.delete(f"/api/me/addresses/{random_id}"),
    ]
    for resp in responses:
        assert resp.status_code == 401
        _assert_error_envelope(resp.json())


def test_get_and_update_profile(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    user_id, headers = _register_user(client, cleanup_users)

    missing = client.get("/api/me/profile", headers=headers)
    assert missing.status_code == 404
    assert _assert_error_envelope(missing.json())["code"] == "profile_not_found"

    put_resp = client.put(
        "/api/me/profile",
        headers=headers,
        json={
            "diet": "eggetarian",
            "allergens": ["peanut", "dairy"],
            "city": "bengaluru",
            "budget": 450,
        },
    )
    assert put_resp.status_code == 200
    assert put_resp.json() == {
        "diet": "eggetarian",
        "allergens": ["dairy", "peanut"],
        "city": "Bengaluru",
        "budget": 450,
    }

    with db_session_factory() as db:
        stored = db.get(UserProfile, user_id)
        assert stored is not None
        assert stored.diet == "eggetarian"
        assert stored.budget_paise == 45000
        assert stored.city == "Bengaluru"

    get_resp = client.get("/api/me/profile", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json() == put_resp.json()


def test_invalid_diet_returns_422(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    _, headers = _register_user(client, cleanup_users)
    for bad_diet in ("egg", "vegan"):
        resp = client.put(
            "/api/me/profile",
            headers=headers,
            json={"diet": bad_diet, "allergens": [], "city": "Mumbai", "budget": 300},
        )
        assert resp.status_code == 422
        assert _assert_error_envelope(resp.json())["code"] == "validation_error"


def test_unknown_allergen_returns_422(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    _, headers = _register_user(client, cleanup_users)
    resp = client.put(
        "/api/me/profile",
        headers=headers,
        json={"diet": "veg", "allergens": ["sesame"], "city": "Delhi", "budget": 300},
    )
    assert resp.status_code == 422
    assert _assert_error_envelope(resp.json())["code"] == "validation_error"

    bad_city = client.put(
        "/api/me/profile",
        headers=headers,
        json={"diet": "veg", "allergens": [], "city": "Kolkata", "budget": 300},
    )
    assert bad_city.status_code == 422
    _assert_error_envelope(bad_city.json())

    bad_budget = client.put(
        "/api/me/profile",
        headers=headers,
        json={"diet": "veg", "allergens": [], "city": "Delhi", "budget": 150.5},
    )
    assert bad_budget.status_code == 422
    _assert_error_envelope(bad_budget.json())

    # Whole float budget, trimmed/capitalized diet, and canonical city alias succeed
    ok_resp = client.put(
        "/api/me/profile",
        headers=headers,
        json={"diet": "Veg", "allergens": [], "city": "Bangalore", "budget": 500.0},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {
        "diet": "veg",
        "allergens": [],
        "city": "Bengaluru",
        "budget": 500,
    }


def test_put_replaces_allergen_list(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    user_id, headers = _register_user(client, cleanup_users)

    first = client.put(
        "/api/me/profile",
        headers=headers,
        json={
            "diet": "jain",
            "allergens": ["peanut", "peanuts", "nuts", "dairy", "milk"],
            "city": "pune",
            "budget": 500,
        },
    )
    assert first.status_code == 200
    assert first.json()["allergens"] == ["dairy", "peanut", "tree_nut"]
    assert first.json()["city"] == "Pune"

    second = client.put(
        "/api/me/profile",
        headers=headers,
        json={
            "diet": "jain",
            "allergens": ["gluten"],
            "city": "Pune",
            "budget": None,
        },
    )
    assert second.status_code == 200
    assert second.json()["allergens"] == ["gluten"]
    assert second.json()["budget"] is None

    with db_session_factory() as db:
        codes = set(
            db.scalars(
                select(UserAllergen.allergen).where(UserAllergen.user_id == user_id)
            ).all()
        )
        assert codes == {"gluten"}

    cleared = client.put(
        "/api/me/profile",
        headers=headers,
        json={"diet": "jain", "allergens": [], "city": "Pune", "budget": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["allergens"] == []

    with db_session_factory() as db:
        codes = set(
            db.scalars(
                select(UserAllergen.allergen).where(UserAllergen.user_id == user_id)
            ).all()
        )
        assert codes == set()


def test_addresses_single_default_and_isolation(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    user_a_id, headers_a = _register_user(client, cleanup_users)
    user_b_id, headers_b = _register_user(client, cleanup_users)

    # First default address for user A (tests alias/casing/whitespace normalization)
    a1 = client.post(
        "/api/me/addresses",
        headers=headers_a,
        json={"city": "Bangalore", "lat": 12.9716, "lng": 77.5946, "is_default": True},
    )
    assert a1.status_code == 201
    assert a1.json()["city"] == "Bengaluru"
    a1_id = a1.json()["id"]

    # Second default address for user A, with spoofed user_id belonging to user B
    a2 = client.post(
        "/api/me/addresses",
        headers=headers_a,
        json={
            "user_id": str(user_b_id),
            "city": " PUNE ",
            "lat": 18.5204,
            "lng": 73.8567,
            "is_default": True,
        },
    )
    assert a2.status_code == 201
    assert a2.json()["city"] == "Pune"
    a2_id = a2.json()["id"]

    # User A has both addresses, with only A2 marked default
    list_a = client.get("/api/me/addresses", headers=headers_a)
    assert list_a.status_code == 200
    items_a = {item["id"]: item for item in list_a.json()}
    assert set(items_a.keys()) == {a1_id, a2_id}
    assert items_a[a1_id]["is_default"] is False
    assert items_a[a2_id]["is_default"] is True

    with db_session_factory() as db:
        owner = db.get(Address, uuid.UUID(a2_id))
        assert owner is not None
        assert owner.user_id == user_a_id

    # User B cannot see or delete User A's addresses (404 on delete)
    list_b = client.get("/api/me/addresses", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json() == []

    del_by_b = client.delete(f"/api/me/addresses/{a2_id}", headers=headers_b)
    assert del_by_b.status_code == 404
    assert _assert_error_envelope(del_by_b.json())["code"] == "address_not_found"

    # User A can delete their own address
    del_by_a = client.delete(f"/api/me/addresses/{a2_id}", headers=headers_a)
    assert del_by_a.status_code == 204

    list_a_after = client.get("/api/me/addresses", headers=headers_a)
    assert list_a_after.status_code == 200
    assert [item["id"] for item in list_a_after.json()] == [a1_id]
