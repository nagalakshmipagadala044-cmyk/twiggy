"""Bearer-token ASGI authentication and request-scoped context for /mcp."""
from __future__ import annotations

import contextvars
import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.auth.dependencies import AuthContext, get_auth_context
from app.db.session import get_session_factory
from app.errors import AppError

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_current_auth: contextvars.ContextVar[AuthContext | None] = contextvars.ContextVar(
    "mcp_current_auth",
    default=None,
)


def get_mcp_auth() -> AuthContext:
    """Return the AuthContext bound to the current /mcp request."""
    auth = _current_auth.get()
    if auth is None:
        raise AppError(
            status_code=401,
            code="missing_token",
            message="Authentication required",
        )
    return auth


def _get_header(scope: Scope, target: bytes) -> str | None:
    for key, value in scope.get("headers") or ():
        if key.lower() == target:
            return value.decode("latin-1")
    return None


async def _send_json_error(
    send: Send,
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
    headers: dict[str, str] | None = None,
) -> None:
    body = json.dumps(
        {
            "error": {
                "code": code,
                "message": message,
                "details": details,
            }
        }
    ).encode("utf-8")
    raw_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    for name, value in (headers or {}).items():
        raw_headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": raw_headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


class MCPAuthMiddleware:
    """Validate Authorization: Bearer on every HTTP request to /mcp."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        auth_header = _get_header(scope, b"authorization")
        db = get_session_factory()()
        try:
            auth_ctx = get_auth_context(authorization=auth_header, db=db)
        except AppError as exc:
            await _send_json_error(
                send,
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details=exc.details,
                headers=exc.headers,
            )
            return
        finally:
            db.close()

        token = _current_auth.set(auth_ctx)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_auth.reset(token)
