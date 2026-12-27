"""Thin REST API client for evaluation runs (token creation, cart, and orders)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

from app.agent.llm import RateLimited

DEFAULT_API_TIMEOUT_SECONDS = 30.0
DEFAULT_HEALTHZ_TIMEOUT_SECONDS = 90.0
DEFAULT_HEALTHZ_POLL_SECONDS = 2.0


class EvalAPIError(RuntimeError):
    """Raised on non-429 REST API failures without leaking bearer tokens."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"HTTP {status_code} ({code}): {message}")
        self.status_code = status_code
        self.code = code
        self.message = message


class EvalNetworkError(EvalAPIError):
    """Raised on ConnectError, ReadTimeout, or HTTP 5xx from the API."""


class EvalAPIClientProtocol(Protocol):
    async def check_healthz(self) -> bool: ...

    async def create_eval_token(self, profile: dict[str, Any]) -> str: ...

    async def get_cart(self, token: str) -> dict[str, Any]: ...

    async def get_orders(self, token: str) -> list[dict[str, Any]]: ...


async def wait_for_healthz(
    api_client: EvalAPIClientProtocol,
    *,
    timeout_seconds: float = DEFAULT_HEALTHZ_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_HEALTHZ_POLL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll GET /healthz until HTTP 200 or timeout_seconds elapses."""
    start = clock_fn()
    while True:
        if await api_client.check_healthz():
            return True
        elapsed = clock_fn() - start
        remaining = timeout_seconds - elapsed
        if remaining <= 0:
            return False
        await sleep_fn(min(poll_interval_seconds, remaining))


def _parse_error(response: httpx.Response) -> tuple[str, str]:
    try:
        body = response.json()
    except ValueError:
        return "http_error", (response.text or "")[:200]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        return str(err.get("code") or "http_error"), str(err.get("message") or "")[:200]
    return "http_error", str(body)[:200]


class HTTPEvalAPIClient:
    """Async httpx client targeting a deployed or local Twiggy Genie REST API."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = DEFAULT_API_TIMEOUT_SECONDS,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._external_client = http_client

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        headers: dict[str, str] = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"

        url = f"{self.base_url}{path}"
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout)
        try:
            try:
                response = await client.request(method, url, headers=headers, json=json_body)
            except (httpx.ConnectError, httpx.ReadTimeout) as exc:
                raise EvalNetworkError(0, "network_error", type(exc).__name__) from None
            except httpx.HTTPError as exc:
                raise EvalAPIError(0, "network_error", type(exc).__name__) from None

            if response.status_code == 429:
                raise RateLimited(
                    f"REST API rate limited (HTTP 429) on {method} {path}",
                    providers=("api",),
                )
            if response.status_code >= 500:
                code, message = _parse_error(response)
                raise EvalNetworkError(response.status_code, code, message)
            if response.status_code >= 400:
                code, message = _parse_error(response)
                raise EvalAPIError(response.status_code, code, message)

            try:
                return response.json()
            except ValueError:
                raise EvalAPIError(response.status_code, "invalid_json", "Invalid JSON response") from None
        finally:
            if owns_client:
                await client.aclose()

    async def check_healthz(self) -> bool:
        """Return True when GET /healthz responds with HTTP 200."""
        url = f"{self.base_url}/healthz"
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await client.get(url)
            return response.status_code == 200
        except httpx.HTTPError:
            return False
        finally:
            if owns_client:
                await client.aclose()

    async def create_eval_token(self, profile: dict[str, Any]) -> str:
        """Create a fresh eval user with the given profile and return its bearer token."""
        data = await self._request("POST", "/api/eval/token", json_body=profile)
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise EvalAPIError(200, "missing_token", "Response did not include a token")
        return token

    async def get_cart(self, token: str) -> dict[str, Any]:
        """Read the user's current active cart from REST state."""
        data = await self._request("GET", "/api/cart", token=token)
        if not isinstance(data, dict):
            raise EvalAPIError(200, "invalid_cart", "Expected cart JSON object")
        return data

    async def get_orders(self, token: str) -> list[dict[str, Any]]:
        """List all orders belonging to the user from REST state."""
        data = await self._request("GET", "/api/orders", token=token)
        if not isinstance(data, list):
            raise EvalAPIError(200, "invalid_orders", "Expected orders JSON list")
        return data
