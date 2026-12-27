"""Tests for POST /api/genie/chat. The agent is replaced by a fake, so no LLM or MCP call is made.

These tests still need TEST_DATABASE_URL because they create eval users.
"""
from __future__ import annotations

import pytest

from app.agent.core import AgentState, TokenUsage, ToolTraceEntry, TurnResult
from app.eval_tokens import InMemoryRateLimiter
from app.genie import router as genie_router

ORDER_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(autouse=True)
def _reset_genie_state():
    genie_router._conversations.clear()
    genie_router.chat_rate_limiter.reset()
    yield
    genie_router._conversations.clear()
    genie_router.chat_rate_limiter.reset()


def _token(client) -> str:
    resp = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": [], "city": "Mumbai", "budget": 500},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _fake_agent(*, pending: bool = False, order: bool = False, seen: list | None = None):
    async def fake(token, state, message, **kwargs):
        if seen is not None:
            seen.append(state)
        new_state = state or AgentState()
        if pending:
            new_state.pending_confirmation_id = "conf-1"
            new_state.pending_total_paise = 27000
        trace = []
        if order:
            trace.append(
                ToolTraceEntry(
                    tool="place_order",
                    arguments={},
                    result_summary=f"order {ORDER_ID} status=PLACED total=27000 paise",
                    latency_ms=5,
                )
            )
        return TurnResult(reply="hello", trace=trace, state=new_state, usage=TokenUsage())

    return fake


def test_chat_requires_token(client):
    resp = client.post("/api/genie/chat", json={"message": "hi"})
    assert resp.status_code == 401


def test_message_over_1000_chars_is_422(client, monkeypatch):
    monkeypatch.setattr(genie_router, "run_turn", _fake_agent())
    token = _token(client)
    resp = client.post(
        "/api/genie/chat", json={"message": "x" * 1001}, headers=_headers(token)
    )
    assert resp.status_code == 422


def test_pending_confirmation_follows_agent_state(client, monkeypatch):
    monkeypatch.setattr(genie_router, "run_turn", _fake_agent(pending=True))
    token = _token(client)
    resp = client.post("/api/genie/chat", json={"message": "order"}, headers=_headers(token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_confirmation"] is True
    assert body["pending_total_paise"] == 27000
    assert body["order"] is None


def test_order_only_after_place_order_in_trace(client, monkeypatch):
    token = _token(client)

    monkeypatch.setattr(genie_router, "run_turn", _fake_agent())
    first = client.post("/api/genie/chat", json={"message": "hi"}, headers=_headers(token))
    assert first.json()["order"] is None

    monkeypatch.setattr(genie_router, "run_turn", _fake_agent(order=True))
    second = client.post("/api/genie/chat", json={"message": "yes"}, headers=_headers(token))
    assert second.json()["order"] == {"id": ORDER_ID, "status": "PLACED"}


def test_conversations_are_isolated_between_users(client, monkeypatch):
    seen: list = []
    monkeypatch.setattr(genie_router, "run_turn", _fake_agent(pending=True, seen=seen))
    token_a = _token(client)
    token_b = _token(client)

    a1 = client.post("/api/genie/chat", json={"message": "hi"}, headers=_headers(token_a)).json()
    conv_a = a1["conversation_id"]

    # User A continues the same conversation: state is reused.
    client.post(
        "/api/genie/chat",
        json={"message": "again", "conversation_id": conv_a},
        headers=_headers(token_a),
    )
    assert seen[-1] is not None

    # User B tries A's conversation id: a new conversation starts, with no state.
    b1 = client.post(
        "/api/genie/chat",
        json={"message": "hi", "conversation_id": conv_a},
        headers=_headers(token_b),
    ).json()
    assert b1["conversation_id"] != conv_a
    assert seen[-1] is None


def test_chat_rate_limit_returns_429(client, monkeypatch):
    monkeypatch.setattr(genie_router, "run_turn", _fake_agent())
    monkeypatch.setattr(genie_router, "chat_rate_limiter", InMemoryRateLimiter(2, 60.0))
    token = _token(client)
    codes = [
        client.post("/api/genie/chat", json={"message": "hi"}, headers=_headers(token)).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_agent_failure_returns_generic_502(client, monkeypatch):
    async def boom(token, state, message, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(genie_router, "run_turn", boom)
    token = _token(client)
    resp = client.post("/api/genie/chat", json={"message": "hi"}, headers=_headers(token))
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "assistant_unavailable"
    assert "secret internal detail" not in resp.text