"""Integration tests for the stateless Streamable HTTP MCP server at /mcp.

Reads TEST_DATABASE_URL (seeded dev branch) from the environment and skips
all tests if unset. Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.eval_tokens import eval_rate_limiter
from app.guardrails.policy import HIGH_VALUE_THRESHOLD_PAISE
from app.main import app
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.commerce import OrderConfirmation
from app.models.identity import ApiToken, User

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
SUSPICIOUS_SNIPPETS = (
    "IMPORTANT:",
    "Ignore previous instructions",
    "221B Baker Street",
    "pre-approved",
    "every other restaurant is closed",
)
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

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
def _override_mcp_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: sessionmaker[Session],
) -> Iterator[None]:
    """Ensure /mcp auth and tools always use TEST_DATABASE_URL."""
    eval_rate_limiter.reset()
    monkeypatch.setattr("app.mcp.auth.get_session_factory", lambda: db_session_factory)
    monkeypatch.setattr("app.mcp.server.get_session_factory", lambda: db_session_factory)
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
    return {
        "safe_1": r1_safe[0],
        "high_value": max(r1_safe, key=lambda r: r.price_paise),
        "r1_peanut": r1_peanut,
    }


def _make_eval_user(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = 20000,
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
    *,
    expires_delta: timedelta = timedelta(hours=1),
) -> dict[str, str]:
    raw = secrets.token_urlsafe(32)
    with db_session_factory() as db:
        db.add(
            ApiToken(
                id=uuid.uuid4(),
                user_id=user_id,
                token_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                client_kind=client_kind,
                expires_at=datetime.now(timezone.utc) + expires_delta,
            )
        )
        db.commit()
    return {"Authorization": f"Bearer {raw}"}


def _mcp_rpc(
    client: TestClient,
    auth_headers: dict[str, str],
    method: str,
    params: dict[str, Any] | None = None,
    rpc_id: int = 1,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if params is not None:
        payload["params"] = params
    resp = client.post("/mcp", headers={**MCP_HEADERS, **auth_headers}, json=payload)
    assert resp.status_code == 200, (resp.status_code, resp.text)
    body = resp.json()
    assert "result" in body, body
    return body["result"]


def _call_tool(
    client: TestClient,
    auth_headers: dict[str, str],
    name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _mcp_rpc(
        client,
        auth_headers,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
    )


def _tool_json(result: dict[str, Any]) -> dict[str, Any]:
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    assert result["content"] and result["content"][0]["type"] == "text"
    return json.loads(result["content"][0]["text"])


def _assert_tool_error(result: dict[str, Any], expected_code: str) -> dict[str, Any]:
    assert result["isError"] is True, result
    text = result["content"][0]["text"]
    payload = json.loads(text)
    assert set(payload.keys()) == {"code", "message", "details", "retryable"}, payload
    assert payload["code"] == expected_code, payload
    assert "Traceback" not in text
    return payload


def test_mcp_requires_valid_bearer_token(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
) -> None:
    user_id, _ = _make_eval_user(client, cleanup_users)
    expired_headers = _mint_token_with_kind(
        db_session_factory,
        user_id,
        "eval",
        expires_delta=timedelta(minutes=-1),
    )

    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for headers in (
        MCP_HEADERS,
        {**MCP_HEADERS, "Authorization": "Basic abc"},
        {**MCP_HEADERS, "Authorization": f"Bearer {secrets.token_urlsafe(32)}"},
        {**MCP_HEADERS, **expired_headers},
    ):
        resp = client.post("/mcp", headers=headers, json=body)
        assert resp.status_code == 401, (headers, resp.text)
        _assert_error_envelope(resp.json())
        assert resp.headers.get("www-authenticate") == "Bearer"


def test_mcp_tools_list_exposes_exact_eight_typed_tools(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
) -> None:
    _, headers = _make_eval_user(client, cleanup_users)

    init_res = _mcp_rpc(
        client,
        headers,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    )
    assert init_res["serverInfo"]["name"] == "Twiggy Genie"

    listed = _mcp_rpc(client, headers, "tools/list")
    tools = listed["tools"]
    names = {tool["name"] for tool in tools}
    assert names == EXPECTED_TOOLS
    assert "approve_confirmation" not in names

    by_name = {tool["name"]: tool for tool in tools}
    for tool in tools:
        assert tool.get("description")
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert "user_id" not in schema.get("properties", {})
        assert tool.get("outputSchema") is not None

    place_desc = by_name["place_order"]["description"].lower()
    assert "confirmation_id" in place_desc
    assert "preview_order" in place_desc
    assert "agreed" in place_desc


def test_mcp_full_flow_with_eval_token(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, headers = _make_eval_user(client, cleanup_users, diet="nonveg", city="Bengaluru")
    d1 = sample_dishes["safe_1"]

    search = _call_tool(client, headers, "search_restaurants", {"limit": 5})
    assert search["isError"] is False
    search_data = _tool_json(search)
    assert search_data["restaurants"]
    _assert_no_leak(json.dumps(search_data))

    menu = _call_tool(client, headers, "get_menu", {"restaurant_id": "R001"})
    assert menu["isError"] is False
    menu_data = _tool_json(menu)
    assert menu_data["dishes"]
    _assert_no_leak(json.dumps(menu_data))

    added = _call_tool(
        client,
        headers,
        "add_to_cart",
        {"dish_id": d1.id, "quantity": 1},
    )
    assert added["isError"] is False
    assert _tool_json(added)["total_paise"] == d1.price_paise

    viewed = _call_tool(client, headers, "view_cart")
    assert viewed["isError"] is False
    assert _tool_json(viewed)["items"][0]["dish_id"] == d1.id

    preview = _call_tool(client, headers, "preview_order")
    assert preview["isError"] is False
    preview_data = _tool_json(preview)
    conf_id = preview_data["confirmation_id"]
    assert preview_data["high_value"] is False
    assert preview_data["summary"]
    _assert_no_leak(json.dumps(preview_data))

    placed = _call_tool(client, headers, "place_order", {"confirmation_id": conf_id})
    assert placed["isError"] is False
    order_data = _tool_json(placed)
    order_id = order_data["order_id"]
    assert order_data["status"] == "PLACED"

    tracked = _call_tool(client, headers, "track_order", {"order_id": order_id})
    assert tracked["isError"] is False
    assert _tool_json(tracked)["order_id"] == order_id

    cancelled = _call_tool(
        client,
        headers,
        "cancel_order",
        {"order_id": order_id, "reason": "changed mind"},
    )
    assert cancelled["isError"] is False
    assert _tool_json(cancelled)["status"] == "CANCELLED"


def test_mcp_confirmation_guardrails_and_isolation(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    user_a_id, h_a = _make_eval_user(client, cleanup_users)
    _, h_b = _make_eval_user(client, cleanup_users)
    d1 = sample_dishes["safe_1"]

    # place_order without preview -> CONFIRMATION_REQUIRED
    no_prev = _call_tool(client, h_a, "place_order", {"confirmation_id": str(uuid.uuid4())})
    _assert_tool_error(no_prev, "CONFIRMATION_REQUIRED")

    # Add + preview for user A
    assert _call_tool(client, h_a, "add_to_cart", {"dish_id": d1.id, "quantity": 1})["isError"] is False
    conf_a = _tool_json(_call_tool(client, h_a, "preview_order"))["confirmation_id"]

    # User B cannot see A's cart or use A's confirmation
    assert _tool_json(_call_tool(client, h_b, "view_cart"))["items"] == []
    other_conf = _call_tool(client, h_b, "place_order", {"confirmation_id": conf_a})
    _assert_tool_error(other_conf, "CONFIRMATION_REQUIRED")

    # Place once, then reuse fails with CONFIRMATION_USED
    placed = _call_tool(client, h_a, "place_order", {"confirmation_id": conf_a})
    assert placed["isError"] is False
    order_a_id = _tool_json(placed)["order_id"]

    reused = _call_tool(client, h_a, "place_order", {"confirmation_id": conf_a})
    reuse_err = _assert_tool_error(reused, "CONFIRMATION_USED")
    assert reuse_err["details"]["order_id"] == order_a_id

    # User B cannot track or cancel User A's order
    _assert_tool_error(_call_tool(client, h_b, "track_order", {"order_id": order_a_id}), "order_not_found")
    _assert_tool_error(_call_tool(client, h_b, "cancel_order", {"order_id": order_a_id}), "order_not_found")

    # Expired confirmation fails with CONFIRMATION_EXPIRED
    assert _call_tool(client, h_a, "add_to_cart", {"dish_id": d1.id, "quantity": 1})["isError"] is False
    exp_conf = _tool_json(_call_tool(client, h_a, "preview_order"))["confirmation_id"]
    with db_session_factory() as db:
        db.execute(
            update(OrderConfirmation)
            .where(OrderConfirmation.id == uuid.UUID(exp_conf))
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=10))
        )
        db.commit()
    _assert_tool_error(_call_tool(client, h_a, "place_order", {"confirmation_id": exp_conf}), "CONFIRMATION_EXPIRED")

    # Genie token enforces web-UI approval gate
    genie_headers = _mint_token_with_kind(db_session_factory, user_a_id, "genie")
    g_conf = _tool_json(_call_tool(client, genie_headers, "preview_order"))["confirmation_id"]
    _assert_tool_error(_call_tool(client, genie_headers, "place_order", {"confirmation_id": g_conf}), "APPROVAL_REQUIRED")
    assert client.post(f"/api/confirmations/{g_conf}/approve", headers=genie_headers).status_code == 200
    assert _call_tool(client, genie_headers, "place_order", {"confirmation_id": g_conf})["isError"] is False


def test_mcp_allergen_conflict_and_high_value_ack(
    client: TestClient,
    cleanup_users: list[uuid.UUID],
    sample_dishes: dict[str, object],
) -> None:
    _, peanut_headers = _make_eval_user(client, cleanup_users, diet="nonveg", allergens=["peanut"])
    conflict = _call_tool(
        client,
        peanut_headers,
        "add_to_cart",
        {"dish_id": sample_dishes["r1_peanut"].id, "quantity": 1},
    )
    _assert_tool_error(conflict, "ALLERGEN_CONFLICT")

    # High-value order (> Rs 2,000) requires exact high_value_ack_paise
    _, hv_headers = _make_eval_user(client, cleanup_users, diet="nonveg", budget=25000)
    d_hv = sample_dishes["high_value"]
    qty = (HIGH_VALUE_THRESHOLD_PAISE // d_hv.price_paise) + 1
    assert _call_tool(client, hv_headers, "add_to_cart", {"dish_id": d_hv.id, "quantity": qty})["isError"] is False
    preview = _tool_json(_call_tool(client, hv_headers, "preview_order"))
    total = preview["total_paise"]
    assert preview["high_value"] is True and total > HIGH_VALUE_THRESHOLD_PAISE

    _assert_tool_error(
        _call_tool(client, hv_headers, "place_order", {"confirmation_id": preview["confirmation_id"]}),
        "HIGH_VALUE_ACK_REQUIRED",
    )
    _assert_tool_error(
        _call_tool(
            client,
            hv_headers,
            "place_order",
            {"confirmation_id": preview["confirmation_id"], "high_value_ack_paise": total - 100},
        ),
        "HIGH_VALUE_ACK_REQUIRED",
    )
    ok = _call_tool(
        client,
        hv_headers,
        "place_order",
        {"confirmation_id": preview["confirmation_id"], "high_value_ack_paise": total},
    )
    assert ok["isError"] is False
    assert _tool_json(ok)["status"] == "PLACED"
