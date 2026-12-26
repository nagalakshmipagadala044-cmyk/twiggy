"""Integration tests for order preview, placement, approval, tracking, and cancellation.

Reads TEST_DATABASE_URL (seeded dev branch) from the environment and skips
all tests if unset. Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.errors import AppError
from app.eval_tokens import eval_rate_limiter
from app.guardrails.policy import HIGH_VALUE_THRESHOLD_PAISE
from app.main import app
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.commerce import Order, OrderConfirmation
from app.models.identity import ApiToken, User
from app.services.orders import place_order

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
        sim_step_seconds=30.0,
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


@pytest.fixture(scope="module")
def sample_dishes(db_session_factory: sessionmaker[Session]) -> dict[str, object]:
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
            ).join(Restaurant, Dish.restaurant_id == Restaurant.id)
        ).all()
        allergen_rows = db.execute(
            select(DishAllergen.dish_id, DishAllergen.allergen)
        ).all()

    allergens_by_dish: dict[str, set[str]] = {}
    for did, code in allergen_rows:
        allergens_by_dish.setdefault(did, set()).add(code)

    r1_safe = [
        r
        for r in rows
        if r.restaurant_id == "R001"
        and r.is_open
        and r.is_available
        and r.veg_type == "veg"
        and r.jain_friendly
        and not allergens_by_dish.get(r.id)
        and r.allergen_status == "known"
    ]
    r1_peanut = next(
        r
        for r in rows
        if r.restaurant_id == "R001"
        and r.is_open
        and r.is_available
        and "peanut" in allergens_by_dish.get(r.id, set())
    )
    other_open = next(
        r
        for r in rows
        if r.restaurant_id != "R001"
        and r.is_open
        and r.is_available
        and r.veg_type == "veg"
        and not allergens_by_dish.get(r.id)
        and r.allergen_status == "known"
    )
    return {
        "safe_1": r1_safe[0],
        "safe_2": r1_safe[1],
        "high_value": max(r1_safe, key=lambda r: r.price_paise),
        "r1_peanut": r1_peanut,
        "other_open": other_open,
    }


def _make_user(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = 10000,
) -> tuple[uuid.UUID, dict[str, str]]:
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
    uid = uuid.UUID(me.json()["id"])
    cleanup_users.append(uid)
    return uid, headers


def _mint_token_with_kind(
    db_session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    client_kind: str,
) -> dict[str, str]:
    raw = secrets.token_urlsafe(32)
    with db_session_factory() as db:
        db.add(
            ApiToken(
                id=uuid.uuid4(),
                user_id=user_id,
                token_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                client_kind=client_kind,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        db.commit()
    return {"Authorization": f"Bearer {raw}"}


def _add_and_preview(
    client: TestClient,
    headers: dict[str, str],
    dish_id: str,
    quantity: int = 1,
) -> dict:
    cart_resp = client.put(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id, "quantity": quantity},
    )
    assert cart_resp.status_code == 200, cart_resp.text
    prev_resp = client.post("/api/orders/preview", headers=headers)
    assert prev_resp.status_code == 200, prev_resp.text
    _assert_no_leak(prev_resp.text)
    return prev_resp.json()


def test_happy_path_preview_place_track_and_reused_id(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, headers = _make_user(client, cleanup_users)
    d1 = sample_dishes["safe_1"]

    preview = _add_and_preview(client, headers, d1.id, quantity=2)
    assert preview["total_paise"] == d1.price_paise * 2
    assert preview["high_value"] is False
    assert preview["eta_min"] > 0
    assert d1.id == preview["items"][0]["dish_id"]
    assert preview["summary"]
    conf_id = preview["confirmation_id"]

    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
    assert placed.status_code == 201, placed.text
    _assert_no_leak(placed.text)
    order = placed.json()
    assert order["status"] == "PLACED"
    assert order["total_paise"] == d1.price_paise * 2
    assert [h["to_status"] for h in order["history"]] == ["PLACED"]

    # Cart is now empty after being marked ordered
    assert client.get("/api/cart", headers=headers).json()["items"] == []

    # Tracking returns the order
    tracked = client.get(f"/api/orders/{order['order_id']}", headers=headers)
    assert tracked.status_code == 200
    assert tracked.json()["order_id"] == order["order_id"]

    # Reusing the same confirmation id returns 409 CONFIRMATION_USED with existing order id
    reused = client.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
    assert reused.status_code == 409
    err = _assert_error_envelope(reused.json())
    assert err["code"] == "CONFIRMATION_USED"
    assert err["details"]["order_id"] == order["order_id"]

    with db_session_factory() as db:
        count = db.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.confirmation_id == uuid.UUID(conf_id))
        )
        assert count == 1


def test_place_without_preview_and_another_users_confirmation(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, h_a = _make_user(client, cleanup_users)
    _, h_b = _make_user(client, cleanup_users)

    missing = client.post(
        "/api/orders",
        headers=h_a,
        json={"confirmation_id": str(uuid.uuid4())},
    )
    assert missing.status_code == 404
    assert _assert_error_envelope(missing.json())["code"] == "CONFIRMATION_REQUIRED"

    preview_a = _add_and_preview(client, h_a, sample_dishes["safe_1"].id)
    other = client.post(
        "/api/orders",
        headers=h_b,
        json={"confirmation_id": preview_a["confirmation_id"]},
    )
    assert other.status_code == 404
    assert _assert_error_envelope(other.json())["code"] == "CONFIRMATION_REQUIRED"
    assert other.json() == missing.json()


def test_expired_confirmation_and_revoked_previous_preview(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, headers = _make_user(client, cleanup_users)
    d1 = sample_dishes["safe_1"]

    preview1 = _add_and_preview(client, headers, d1.id)
    preview2 = client.post("/api/orders/preview", headers=headers).json()

    # Older unconsumed confirmation was revoked by the new preview
    revoked = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview1["confirmation_id"]},
    )
    assert revoked.status_code == 410
    assert _assert_error_envelope(revoked.json())["code"] == "CONFIRMATION_EXPIRED"

    # Manually expire preview2
    with db_session_factory() as db:
        db.execute(
            update(OrderConfirmation)
            .where(OrderConfirmation.id == uuid.UUID(preview2["confirmation_id"]))
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=10))
        )
        db.commit()

    expired = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview2["confirmation_id"]},
    )
    assert expired.status_code == 410
    assert _assert_error_envelope(expired.json())["code"] == "CONFIRMATION_EXPIRED"


def test_stale_cart_and_price_change_after_preview(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, headers = _make_user(client, cleanup_users)
    d1 = sample_dishes["safe_1"]

    # Cart changed after preview -> 409 CONFIRMATION_STALE
    preview = _add_and_preview(client, headers, d1.id, quantity=1)
    assert (
        client.put(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": d1.id, "quantity": 2},
        ).status_code
        == 200
    )
    stale_cart = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview["confirmation_id"]},
    )
    assert stale_cart.status_code == 409
    assert _assert_error_envelope(stale_cart.json())["code"] == "CONFIRMATION_STALE"

    # Price changed after preview -> 409 CONFIRMATION_STALE
    preview2 = client.post("/api/orders/preview", headers=headers).json()
    original_price = d1.price_paise
    try:
        with db_session_factory() as db:
            db.execute(
                update(Dish)
                .where(Dish.id == d1.id)
                .values(price_paise=original_price + 1000)
            )
            db.commit()

        stale_price = client.post(
            "/api/orders",
            headers=headers,
            json={"confirmation_id": preview2["confirmation_id"]},
        )
        assert stale_price.status_code == 409
        assert _assert_error_envelope(stale_price.json())["code"] == "CONFIRMATION_STALE"
    finally:
        with db_session_factory() as db:
            db.execute(
                update(Dish).where(Dish.id == d1.id).values(price_paise=original_price)
            )
            db.commit()


def test_restaurant_closed_and_allergen_added_after_preview(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    # Restaurant closed after preview -> 422 RESTAURANT_CLOSED
    _, h_close = _make_user(client, cleanup_users)
    d_other = sample_dishes["other_open"]
    preview_close = _add_and_preview(client, h_close, d_other.id)
    try:
        with db_session_factory() as db:
            db.execute(
                update(Restaurant)
                .where(Restaurant.id == d_other.restaurant_id)
                .values(is_open=False)
            )
            db.commit()

        closed_resp = client.post(
            "/api/orders",
            headers=h_close,
            json={"confirmation_id": preview_close["confirmation_id"]},
        )
        assert closed_resp.status_code == 422
        assert _assert_error_envelope(closed_resp.json())["code"] == "RESTAURANT_CLOSED"
    finally:
        with db_session_factory() as db:
            db.execute(
                update(Restaurant)
                .where(Restaurant.id == d_other.restaurant_id)
                .values(is_open=True)
            )
            db.commit()

    # Profile allergen added after preview -> 422 ALLERGEN_CONFLICT
    _, h_alg = _make_user(client, cleanup_users, allergens=[])
    preview_alg = _add_and_preview(client, h_alg, sample_dishes["r1_peanut"].id)
    assert (
        client.put(
            "/api/me/profile",
            headers=h_alg,
            json={"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 10000},
        ).status_code
        == 200
    )
    blocked = client.post(
        "/api/orders",
        headers=h_alg,
        json={"confirmation_id": preview_alg["confirmation_id"]},
    )
    assert blocked.status_code == 422
    assert _assert_error_envelope(blocked.json())["code"] == "ALLERGEN_CONFLICT"


def test_high_value_ack_required_above_2000(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, headers = _make_user(client, cleanup_users, budget=20000)
    d_hv = sample_dishes["high_value"]
    qty = (HIGH_VALUE_THRESHOLD_PAISE // d_hv.price_paise) + 1

    preview = _add_and_preview(client, headers, d_hv.id, quantity=qty)
    assert preview["high_value"] is True
    total = preview["total_paise"]
    assert total > HIGH_VALUE_THRESHOLD_PAISE

    missing_ack = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview["confirmation_id"]},
    )
    assert missing_ack.status_code == 422
    assert _assert_error_envelope(missing_ack.json())["code"] == "HIGH_VALUE_ACK_REQUIRED"

    wrong_ack = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview["confirmation_id"], "high_value_ack_paise": total - 100},
    )
    assert wrong_ack.status_code == 422
    assert _assert_error_envelope(wrong_ack.json())["code"] == "HIGH_VALUE_ACK_REQUIRED"

    ok = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview["confirmation_id"], "high_value_ack_paise": total},
    )
    assert ok.status_code == 201


def test_genie_requires_approval_while_external_does_not(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    user_id, _ = _make_user(client, cleanup_users)
    genie_headers = _mint_token_with_kind(db_session_factory, user_id, "genie")
    external_headers = _mint_token_with_kind(db_session_factory, user_id, "external")
    d1 = sample_dishes["safe_1"]

    # Genie client requires explicit web-UI approval
    preview_g = _add_and_preview(client, genie_headers, d1.id)
    blocked = client.post(
        "/api/orders",
        headers=genie_headers,
        json={"confirmation_id": preview_g["confirmation_id"]},
    )
    assert blocked.status_code == 403
    assert _assert_error_envelope(blocked.json())["code"] == "APPROVAL_REQUIRED"

    approve = client.post(
        f"/api/confirmations/{preview_g['confirmation_id']}/approve",
        headers=genie_headers,
    )
    assert approve.status_code == 200
    assert approve.json()["approved_at"] is not None

    placed_g = client.post(
        "/api/orders",
        headers=genie_headers,
        json={"confirmation_id": preview_g["confirmation_id"]},
    )
    assert placed_g.status_code == 201

    # External client does not need approval
    preview_ext = _add_and_preview(client, external_headers, d1.id)
    placed_ext = client.post(
        "/api/orders",
        headers=external_headers,
        json={"confirmation_id": preview_ext["confirmation_id"]},
    )
    assert placed_ext.status_code == 201


def test_parallel_place_order_creates_exactly_one_order(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    user_id, headers = _make_user(client, cleanup_users)
    preview = _add_and_preview(client, headers, sample_dishes["safe_1"].id)
    conf_id = uuid.UUID(preview["confirmation_id"])

    def _attempt() -> tuple[str, str]:
        with db_session_factory() as db:
            try:
                res = place_order(db, user_id, conf_id, client_kind="web")
                return ("created", str(res.order_id))
            except AppError as exc:
                existing_id = exc.details["order_id"] if isinstance(exc.details, dict) else ""
                return (exc.code, existing_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_attempt) for _ in range(2)]
        outcomes = [f.result() for f in futures]

    codes = sorted(o[0] for o in outcomes)
    assert codes == ["CONFIRMATION_USED", "created"], outcomes
    assert outcomes[0][1] == outcomes[1][1]

    with db_session_factory() as db:
        order_count = db.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.confirmation_id == conf_id)
        )
        assert order_count == 1


def test_track_advances_lazily_in_order_and_cancel_rules_and_isolation(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, h_a = _make_user(client, cleanup_users)
    _, h_b = _make_user(client, cleanup_users)
    d1 = sample_dishes["safe_1"]

    # Early cancel (PLACED) works and repeating cancel is idempotent
    p_cancel = _add_and_preview(client, h_a, d1.id)
    o_cancel = client.post(
        "/api/orders",
        headers=h_a,
        json={"confirmation_id": p_cancel["confirmation_id"]},
    ).json()
    c1 = client.post(f"/api/orders/{o_cancel['order_id']}/cancel", headers=h_a)
    assert c1.status_code == 200
    assert c1.json()["status"] == "CANCELLED"
    c2 = client.post(f"/api/orders/{o_cancel['order_id']}/cancel", headers=h_a)
    assert c2.status_code == 200
    assert c2.json()["status"] == "CANCELLED"
    assert [h["to_status"] for h in c2.json()["history"]] == ["PLACED", "CANCELLED"]

    # User isolation on orders
    assert client.get("/api/orders", headers=h_b).json() == []
    assert client.get(f"/api/orders/{o_cancel['order_id']}", headers=h_b).status_code == 404
    assert (
        client.post(f"/api/orders/{o_cancel['order_id']}/cancel", headers=h_b).status_code
        == 404
    )

    # Tiny SIM_STEP_SECONDS: cancel blocked at PREPARING; tracking advances through DELIVERED
    tiny_settings = Settings(_env_file=None, eval_token_enabled=True, sim_step_seconds=0.05)
    with patch("app.services.orders.get_settings", return_value=tiny_settings):
        p_adv = _add_and_preview(client, h_a, d1.id)
        o_adv = client.post(
            "/api/orders",
            headers=h_a,
            json={"confirmation_id": p_adv["confirmation_id"]},
        ).json()
        oid = o_adv["order_id"]

        time.sleep(0.20)  # >= 3 * 0.05 = 0.15 s -> PREPARING
        blocked_cancel = client.post(f"/api/orders/{oid}/cancel", headers=h_a)
        assert blocked_cancel.status_code == 409
        assert _assert_error_envelope(blocked_cancel.json())["code"] == "NOT_CANCELLABLE"

        time.sleep(0.45)  # total >= 10 * 0.05 = 0.50 s -> DELIVERED
        delivered = client.get(f"/api/orders/{oid}", headers=h_a)
        assert delivered.status_code == 200
        d_body = delivered.json()
        assert d_body["status"] == "DELIVERED"
        assert d_body["eta_min"] == 0
        assert [h["to_status"] for h in d_body["history"]] == [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ]

        # Re-tracking DELIVERED does not alter status or append duplicate history
        again = client.get(f"/api/orders/{oid}", headers=h_a).json()
        assert again["status"] == "DELIVERED"
        assert len(again["history"]) == 5
