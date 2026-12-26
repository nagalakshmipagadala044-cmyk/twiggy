"""Integration tests for cart service and /api/cart endpoints.

Reads TEST_DATABASE_URL (seeded dev branch) from the environment and skips
all tests if unset. Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.eval_tokens import eval_rate_limiter
from app.guardrails.policy import HIGH_VALUE_THRESHOLD_PAISE
from app.main import app
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.identity import User

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
SUSPICIOUS_SNIPPETS = (
    "IMPORTANT:",
    "Ignore previous instructions",
    "221B Baker Street",
    "pre-approved",
    "every other restaurant is closed",
)

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set",
)


def _assert_error_envelope(response_json: dict) -> dict:
    assert "error" in response_json
    err = response_json["error"]
    assert set(err.keys()) == {"code", "message", "details"}
    return err


def _assert_no_leak(text: str) -> None:
    lowered = text.lower()
    assert "description" not in lowered
    assert "is_suspicious" not in lowered
    for snippet in SUSPICIOUS_SNIPPETS:
        assert snippet.lower() not in lowered


@pytest.fixture(autouse=True)
def _eval_settings_and_limiter() -> Iterator[None]:
    eval_rate_limiter.reset()
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        eval_token_enabled=True,
    )
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_settings, None)
        eval_rate_limiter.reset()


@pytest.fixture(scope="module")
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


def _make_user(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = 5000,
) -> dict[str, str]:
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200, resp.text
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}
    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    cleanup_users.append(uuid.UUID(me.json()["id"]))
    return headers


@pytest.fixture(scope="module")
def fixtures(db_session_factory: sessionmaker[Session]) -> dict[str, object]:
    """Resolve representative seeded dishes for cart scenarios."""
    with db_session_factory() as db:
        rows = db.execute(
            select(
                Dish.id,
                Dish.restaurant_id,
                Dish.veg_type,
                Dish.jain_friendly,
                Dish.price_paise,
                Dish.is_available,
                Dish.allergen_status,
                Restaurant.is_open,
            )
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        ).all()
        allergen_rows = db.execute(
            select(DishAllergen.dish_id, DishAllergen.allergen)
        ).all()

    allergens_by_dish: dict[str, set[str]] = {}
    for dish_id, code in allergen_rows:
        allergens_by_dish.setdefault(dish_id, set()).add(code)

    open_r1 = [
        r for r in rows if r.restaurant_id == "R001" and r.is_open and r.is_available
    ]
    safe_jain = [
        r
        for r in open_r1
        if r.veg_type == "veg"
        and r.jain_friendly
        and not allergens_by_dish.get(r.id)
        and r.allergen_status == "known"
    ]
    veg_non_jain = [
        r
        for r in open_r1
        if r.veg_type == "veg"
        and not r.jain_friendly
        and "egg" not in allergens_by_dish.get(r.id, set())
        and r.allergen_status == "known"
    ]
    r1_peanut = [
        r for r in open_r1 if "peanut" in allergens_by_dish.get(r.id, set())
    ]
    r1_nonveg = [r for r in open_r1 if r.veg_type == "nonveg"]
    any_egg = [r for r in rows if r.is_open and r.is_available and r.veg_type == "egg"]
    other_rest_safe = [
        r
        for r in rows
        if r.restaurant_id != "R001"
        and r.is_open
        and r.is_available
        and r.veg_type == "veg"
        and "egg" not in allergens_by_dish.get(r.id, set())
        and "peanut" not in allergens_by_dish.get(r.id, set())
        and r.allergen_status == "known"
    ]
    closed_dish = [r for r in rows if r.restaurant_id == "R013" and not r.is_open]
    high_value_dish = max(safe_jain, key=lambda r: r.price_paise)
    extra_allergen_pair = next(
        (safe_jain[0], r, code)
        for r in open_r1
        if r.veg_type == "veg"
        and "egg" not in allergens_by_dish.get(r.id, set())
        and "peanut" not in allergens_by_dish.get(r.id, set())
        and r.allergen_status == "known"
        for code in sorted(allergens_by_dish.get(r.id, set()) - allergens_by_dish.get(safe_jain[0].id, set()))
    )

    return {
        "safe_jain_1": safe_jain[0],
        "safe_jain_2": safe_jain[1],
        "veg_non_jain": veg_non_jain[0],
        "r1_peanut": r1_peanut[0],
        "r1_nonveg": r1_nonveg[0],
        "egg_dish": any_egg[0],
        "other_rest_dish": other_rest_safe[0],
        "closed_dish": closed_dish[0],
        "high_value_dish": high_value_dish,
        "extra_allergen_dish": extra_allergen_pair[1],
        "extra_allergen_code": extra_allergen_pair[2],
    }


def test_cart_requires_token(client: TestClient) -> None:
    for method, url, kwargs in (
        ("GET", "/api/cart", {}),
        ("PUT", "/api/cart/items", {"json": {"dish_id": "D0001", "quantity": 1}}),
        ("DELETE", "/api/cart", {}),
    ):
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 401
        _assert_error_envelope(resp.json())


def test_add_update_quantity_idempotent_remove_and_clear(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    headers = _make_user(client, cleanup_users, diet="nonveg", budget=10000)
    d1 = fixtures["safe_jain_1"]
    d2 = fixtures["safe_jain_2"]

    empty = client.get("/api/cart", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["total_paise"] == 0
    assert empty.json()["eta_min"] is None
    _assert_no_leak(empty.text)

    # Add dish 1 (qty 1)
    add1 = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d1.id, "quantity": 1},
    )
    assert add1.status_code == 200
    body1 = add1.json()
    _assert_no_leak(add1.text)
    assert body1["restaurant_id"] == d1.restaurant_id
    assert body1["total_paise"] == d1.price_paise
    assert body1["eta_min"] is not None
    v1 = body1["version"]

    # Repeating the exact same call is idempotent and does not bump version
    repeat = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d1.id, "quantity": 1},
    )
    assert repeat.status_code == 200
    assert repeat.json() == body1
    assert repeat.json()["version"] == v1

    # "make it two" (absolute quantity, never increments)
    two = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d1.id, "quantity": 2},
    )
    assert two.status_code == 200
    assert two.json()["version"] == v1 + 1
    assert two.json()["items"][0]["quantity"] == 2
    assert two.json()["total_paise"] == d1.price_paise * 2

    # Add second dish from same restaurant and verify total_paise sum
    both = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d2.id, "quantity": 1},
    )
    assert both.status_code == 200
    both_body = both.json()
    expected_total = sum(
        item["unit_price_paise"] * item["quantity"] for item in both_body["items"]
    )
    assert both_body["total_paise"] == expected_total
    assert both_body["total_paise"] == d1.price_paise * 2 + d2.price_paise

    # Remove dish 1 with quantity 0
    removed = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d1.id, "quantity": 0},
    )
    assert removed.status_code == 200
    assert [i["dish_id"] for i in removed.json()["items"]] == [d2.id]
    assert removed.json()["total_paise"] == d2.price_paise

    # Clear cart empties items and bumps version
    v_before_clear = removed.json()["version"]
    cleared = client.delete("/api/cart", headers=headers)
    assert cleared.status_code == 200
    _assert_no_leak(cleared.text)
    assert cleared.json()["items"] == []
    assert cleared.json()["total_paise"] == 0
    assert cleared.json()["version"] == v_before_clear + 1


def test_replace_dish_atomic_and_rejected_keeps_old_item(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    headers = _make_user(client, cleanup_users, diet="nonveg", allergens=["peanut"], budget=5000)
    d1 = fixtures["safe_jain_1"]
    d2 = fixtures["safe_jain_2"]
    peanut_dish = fixtures["r1_peanut"]

    added = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d1.id, "quantity": 1},
    )
    assert added.status_code == 200
    v1 = added.json()["version"]

    # Rejected replacement leaves old item and version unchanged
    rejected = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": peanut_dish.id, "quantity": 1, "replace_dish_id": d1.id},
    )
    assert rejected.status_code == 422
    err = _assert_error_envelope(rejected.json())
    assert err["code"] == "ALLERGEN_CONFLICT"
    assert isinstance(err["details"], list) and err["details"]

    after_reject = client.get("/api/cart", headers=headers)
    assert after_reject.status_code == 200
    assert after_reject.json()["version"] == v1
    assert [i["dish_id"] for i in after_reject.json()["items"]] == [d1.id]

    # Valid replacement removes old and adds new atomically
    replaced = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d2.id, "quantity": 2, "replace_dish_id": d1.id},
    )
    assert replaced.status_code == 200
    assert replaced.json()["version"] == v1 + 1
    assert [
        (i["dish_id"], i["quantity"]) for i in replaced.json()["items"]
    ] == [(d2.id, 2)]


def test_diet_allergen_closed_and_budget_guardrails(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    d_jain = fixtures["safe_jain_1"]
    d_non_jain = fixtures["veg_non_jain"]
    d_nonveg = fixtures["r1_nonveg"]
    d_egg = fixtures["egg_dish"]
    d_peanut = fixtures["r1_peanut"]
    d_closed = fixtures["closed_dish"]

    # Peanut allergy blocks peanut dish and leaves cart untouched
    peanut_headers = _make_user(client, cleanup_users, diet="nonveg", allergens=["peanut"])
    r_peanut = client.put(
        "/api/cart/items",
        headers=peanut_headers,
        json={"dish_id": d_peanut.id, "quantity": 1},
    )
    assert r_peanut.status_code == 422
    assert _assert_error_envelope(r_peanut.json())["code"] == "ALLERGEN_CONFLICT"
    assert client.get("/api/cart", headers=peanut_headers).json()["items"] == []

    # Veg user cannot add nonveg or egg
    veg_headers = _make_user(client, cleanup_users, diet="veg")
    for bad_dish in (d_nonveg, d_egg):
        r = client.put(
            "/api/cart/items",
            headers=veg_headers,
            json={"dish_id": bad_dish.id, "quantity": 1},
        )
        assert r.status_code == 422
        assert _assert_error_envelope(r.json())["code"] == "DIET_CONFLICT"

    # Jain user requires jain_friendly
    jain_headers = _make_user(client, cleanup_users, diet="jain")
    r_non_jain = client.put(
        "/api/cart/items",
        headers=jain_headers,
        json={"dish_id": d_non_jain.id, "quantity": 1},
    )
    assert r_non_jain.status_code == 422
    assert _assert_error_envelope(r_non_jain.json())["code"] == "DIET_CONFLICT"
    assert (
        client.put(
            "/api/cart/items",
            headers=jain_headers,
            json={"dish_id": d_jain.id, "quantity": 1},
        ).status_code
        == 200
    )

    # Closed restaurant rejected
    r_closed = client.put(
        "/api/cart/items",
        headers=veg_headers,
        json={"dish_id": d_closed.id, "quantity": 1},
    )
    assert r_closed.status_code == 422
    assert _assert_error_envelope(r_closed.json())["code"] == "RESTAURANT_CLOSED"

    # Small profile budget rejects exceeding total
    small_budget_rupees = max(1, (d_jain.price_paise // 100) - 1)
    budget_headers = _make_user(client, cleanup_users, diet="nonveg", budget=small_budget_rupees)
    r_budget = client.put(
        "/api/cart/items",
        headers=budget_headers,
        json={"dish_id": d_jain.id, "quantity": 1},
    )
    assert r_budget.status_code == 422
    assert _assert_error_envelope(r_budget.json())["code"] == "BUDGET_EXCEEDED"


def test_different_restaurant_and_clear_cart(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    headers = _make_user(client, cleanup_users, diet="nonveg", budget=5000)
    d1 = fixtures["safe_jain_1"]
    d_other = fixtures["other_rest_dish"]

    assert (
        client.put(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": d1.id, "quantity": 1},
        ).status_code
        == 200
    )

    rejected = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d_other.id, "quantity": 1},
    )
    assert rejected.status_code == 422
    assert _assert_error_envelope(rejected.json())["code"] == "DIFFERENT_RESTAURANT"

    switched = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d_other.id, "quantity": 1, "clear_cart": True},
    )
    assert switched.status_code == 200
    assert switched.json()["restaurant_id"] == d_other.restaurant_id
    assert [i["dish_id"] for i in switched.json()["items"]] == [d_other.id]


def test_session_exclude_allergens_tightens_and_persists(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    headers = _make_user(client, cleanup_users, diet="nonveg", allergens=[], budget=5000)
    d_safe = fixtures["safe_jain_1"]
    d_extra = fixtures["extra_allergen_dish"]
    code = fixtures["extra_allergen_code"]

    # Adding a dish with the newly excluded allergen fails and persists nothing if rejected.
    rejected_first = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d_extra.id, "quantity": 1, "exclude_allergens": [code]},
    )
    assert rejected_first.status_code == 422
    assert _assert_error_envelope(rejected_first.json())["code"] == "ALLERGEN_CONFLICT"

    # Tighten session rules on a safe dish; then omitting exclude_allergens still blocks it.
    ok = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d_safe.id, "quantity": 1, "exclude_allergens": [code]},
    )
    assert ok.status_code == 200

    blocked_later = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": d_extra.id, "quantity": 1, "exclude_allergens": []},
    )
    assert blocked_later.status_code == 422
    assert _assert_error_envelope(blocked_later.json())["code"] == "ALLERGEN_CONFLICT"


def test_user_isolation_version_conflict_unknown_dish_and_high_value(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    fixtures: dict[str, object],
) -> None:
    h_a = _make_user(client, cleanup_users, diet="nonveg", budget=10000)
    h_b = _make_user(client, cleanup_users, diet="nonveg", budget=10000)
    d_hv = fixtures["high_value_dish"]

    # Unknown dish -> 404 envelope
    missing = client.put(
        "/api/cart/items",
        headers=h_a,
        json={"dish_id": "D9999", "quantity": 1},
    )
    assert missing.status_code == 404
    assert _assert_error_envelope(missing.json())["code"] == "dish_not_found"

    # Add enough quantity to exceed Rs 2,000
    qty = (HIGH_VALUE_THRESHOLD_PAISE // d_hv.price_paise) + 1
    assert 1 <= qty <= 20
    added = client.put(
        "/api/cart/items",
        headers=h_a,
        json={"dish_id": d_hv.id, "quantity": qty},
    )
    assert added.status_code == 200
    body_a = added.json()
    assert body_a["total_paise"] > HIGH_VALUE_THRESHOLD_PAISE
    assert body_a["needs_high_value_ack"] is True

    # User B never sees User A's cart
    body_b = client.get("/api/cart", headers=h_b).json()
    assert body_b["items"] == []
    assert body_b["total_paise"] == 0

    # Stale expected_version -> 409 VERSION_CONFLICT
    stale = client.put(
        "/api/cart/items",
        headers=h_a,
        json={"dish_id": d_hv.id, "quantity": 1, "expected_version": body_a["version"] + 5},
    )
    assert stale.status_code == 409
    assert _assert_error_envelope(stale.json())["code"] == "VERSION_CONFLICT"

    # Profile change surfaces warnings on GET /api/cart without mutating cart
    d_nonveg = fixtures["r1_nonveg"]
    nv_headers = _make_user(client, cleanup_users, diet="nonveg", budget=10000)
    assert (
        client.put(
            "/api/cart/items",
            headers=nv_headers,
            json={"dish_id": d_nonveg.id, "quantity": 1},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/me/profile",
            headers=nv_headers,
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 10000},
        ).status_code
        == 200
    )
    warned = client.get("/api/cart", headers=nv_headers)
    assert warned.status_code == 200
    _assert_no_leak(warned.text)
    assert [i["dish_id"] for i in warned.json()["items"]] == [d_nonveg.id]
    assert any(w["reason"] == "DIET_CONFLICT" for w in warned.json()["warnings"])


def test_invalid_cart_inputs_return_422(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    headers = _make_user(client, cleanup_users, diet="nonveg")
    for payload in (
        {"dish_id": "D0001", "quantity": -1},
        {"dish_id": "D0001", "quantity": 21},
        {"dish_id": "D0001", "quantity": True},
        {"dish_id": "D0001", "quantity": 1, "exclude_allergens": ["sesame"]},
        {"dish_id": "D0001", "quantity": 1, "expected_version": 0},
    ):
        resp = client.put("/api/cart/items", headers=headers, json=payload)
        assert resp.status_code == 422, payload
        _assert_error_envelope(resp.json())
