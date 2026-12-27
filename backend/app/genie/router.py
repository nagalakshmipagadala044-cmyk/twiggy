"""Web chat endpoint for the Genie UI.

The browser sends the user's own bearer token. The agent calls this same
server's /mcp with that token, so every tool call runs as that user and goes
through the same guardrails as any external MCP client.

Conversation state lives in process memory, so this assumes a single instance
(fine for one free Render service; use a shared store if you scale out).
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field, field_validator

from app.agent.core import AgentState, ToolTraceEntry, run_turn
from app.agent.llm import RateLimited
from app.auth.dependencies import AuthContext, get_auth_context
from app.errors import AppError
from app.eval_tokens import InMemoryRateLimiter

MAX_MESSAGE_CHARS = 1000
CONVERSATION_TTL_SECONDS = 3600.0
MAX_CONVERSATIONS = 500
CHAT_RATE_LIMIT_REQUESTS = 20
CHAT_RATE_LIMIT_WINDOW_SECONDS = 60.0

router = APIRouter(prefix="/api/genie", tags=["genie"])

chat_rate_limiter = InMemoryRateLimiter(
    max_requests=CHAT_RATE_LIMIT_REQUESTS,
    window_seconds=CHAT_RATE_LIMIT_WINDOW_SECONDS,
)

# The place_order tool summary looks like: "order <uuid> status=PLACED total=... paise".
_ORDER_SUMMARY_RE = re.compile(r"order\s+([0-9a-fA-F-]{36})\s+status=([A-Z_]+)")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    conversation_id: str | None = Field(default=None, max_length=64)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value.strip()


class TraceItem(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result_summary: str
    latency_ms: int
    is_error: bool


class OrderInfo(BaseModel):
    id: str
    status: str


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str
    trace: list[TraceItem]
    pending_confirmation: bool
    pending_total_paise: int | None
    order: OrderInfo | None


@dataclass
class _Conversation:
    state: AgentState | None = None
    last_used: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Keyed by (user_id, conversation_id) so one user can never reach another's chat.
_conversations: "OrderedDict[tuple[str, str], _Conversation]" = OrderedDict()


def _evict(now: float) -> None:
    expired = [
        key
        for key, conv in _conversations.items()
        if now - conv.last_used > CONVERSATION_TTL_SECONDS
    ]
    for key in expired:
        del _conversations[key]
    while len(_conversations) > MAX_CONVERSATIONS:
        _conversations.popitem(last=False)


def _get_conversation(user_id: str, conversation_id: str | None) -> tuple[str, _Conversation]:
    """Return an existing conversation owned by this user, or start a new one.

    A conversation id the caller does not own is simply not found under their
    key, so a fresh conversation (with a new id) is created instead.
    """
    now = time.monotonic()
    _evict(now)
    if conversation_id and (user_id, conversation_id) in _conversations:
        key = (user_id, conversation_id)
    else:
        key = (user_id, str(uuid.uuid4()))
        _conversations[key] = _Conversation()
    conv = _conversations[key]
    conv.last_used = now
    _conversations.move_to_end(key)
    return key[1], conv


def _bearer_token(authorization: str | None) -> str:
    # get_auth_context has already validated this header.
    parts = (authorization or "").split(None, 1)
    return parts[1].strip() if len(parts) == 2 else ""


def _placed_order(trace: list[ToolTraceEntry]) -> OrderInfo | None:
    """Report an order only if place_order really succeeded in this turn."""
    for entry in reversed(trace):
        if entry.tool == "place_order" and not entry.is_error:
            match = _ORDER_SUMMARY_RE.search(entry.result_summary or "")
            if match:
                return OrderInfo(id=match.group(1), status=match.group(2))
    return None


def _assistant_rate_limited() -> AppError:
    return AppError(
        status_code=429,
        code="assistant_rate_limited",
        message="The assistant is busy right now. Please try again in a minute.",
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    auth: AuthContext = Depends(get_auth_context),
    authorization: str | None = Header(default=None),
) -> ChatResponse:
    """Run one Genie turn as the authenticated user."""
    user_key = str(auth.user.id)

    retry_after = chat_rate_limiter.check(user_key)
    if retry_after is not None:
        raise AppError(
            status_code=429,
            code="rate_limited",
            message="Too many messages. Please wait a moment.",
            details={
                "limit": chat_rate_limiter.max_requests,
                "window_seconds": int(chat_rate_limiter.window_seconds),
            },
            headers={"Retry-After": str(retry_after)},
        )

    conversation_id, conv = _get_conversation(user_key, payload.conversation_id)

    # One turn at a time per conversation keeps the agent state consistent.
    async with conv.lock:
        try:
            result = await run_turn(_bearer_token(authorization), conv.state, payload.message)
        except RateLimited:
            raise _assistant_rate_limited()
        except Exception:
            # Details stay out of the response; the exception type is not logged
            # with any token because run_turn never receives one in its message.
            raise AppError(
                status_code=502,
                code="assistant_unavailable",
                message="The assistant could not complete that request. Please try again.",
            )

        if result.error is not None:
            raise _assistant_rate_limited()

        conv.state = result.state
        conv.last_used = time.monotonic()

    state = result.state
    return ChatResponse(
        conversation_id=conversation_id,
        reply=result.reply,
        trace=[
            TraceItem(
                tool=entry.tool,
                arguments=entry.arguments,
                result_summary=entry.result_summary,
                latency_ms=entry.latency_ms,
                is_error=entry.is_error,
            )
            for entry in result.trace
        ],
        pending_confirmation=state.pending_confirmation_id is not None,
        pending_total_paise=state.pending_total_paise,
        order=_placed_order(result.trace),
    )