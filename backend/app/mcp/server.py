"""Stateless Streamable HTTP MCP server built on mcp==1.30.0 (v1 FastMCP API)."""
from __future__ import annotations

import contextlib
import json
import math
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import mcp.types as types
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field, ValidationError

from app.db.session import get_session_factory
from app.errors import AppError
from app.mcp.auth import ASGIApp, MCPAuthMiddleware, Receive, Scope, Send, get_mcp_auth
from app.mcp.schemas import (
    CartOutput,
    MenuOutput,
    OrderOutput,
    OrderPreviewOutput,
    SearchRestaurantsOutput,
)
from app.services.cart import set_item, view_cart as service_view_cart
from app.services.catalog import (
    MenuFilters,
    SearchFilters,
    get_menu as service_get_menu,
    search_restaurants as service_search_restaurants,
)
from app.services.orders import (
    cancel_order as service_cancel_order,
    place_order as service_place_order,
    preview_order as service_preview_order,
    track_order as service_track_order,
)

RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {"VERSION_CONFLICT", "rate_limited", "service_unavailable"}
)


def _is_retryable(exc: AppError) -> bool:
    return exc.status_code >= 500 or exc.code in RETRYABLE_ERROR_CODES


def _error_result(
    code: str,
    message: str,
    details: Any = None,
    *,
    retryable: bool = False,
) -> types.CallToolResult:
    payload = {
        "code": code,
        "message": message,
        "details": details,
        "retryable": retryable,
    }
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload))],
        isError=True,
    )


def _parse_uuid(raw: str, field_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        raise AppError(
            status_code=422,
            code="validation_error",
            message=f"Invalid {field_name}",
        ) from None


def _register_tools(mcp: FastMCP) -> None:
    @mcp.tool(
        name="search_restaurants",
        description=(
            "Search open restaurants in the user's profile city (query matches restaurant "
            "name, cuisine, or dish name; cuisine is a partial match) and return up to 3 "
            "matching safe dishes per restaurant with ETA in minutes. Diet, allergen, and "
            "availability guardrails are enforced using the user's profile; "
            "exclude_allergens can only tighten those rules. Prices are in integer paise "
            "(100 paise = Rs 1)."
        ),
    )
    def search_restaurants(
        query: Annotated[str | None, Field(max_length=100)] = None,
        cuisine: Annotated[str | None, Field(max_length=64)] = None,
        veg_only: bool = False,
        jain_only: bool = False,
        min_rating: Annotated[float | None, Field(ge=0.0, le=5.0)] = None,
        max_price_paise: Annotated[int | None, Field(gt=0)] = None,
        spice: Annotated[int | None, Field(ge=0, le=5)] = None,
        min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
        max_eta_min: Annotated[int | None, Field(ge=0, le=1440)] = None,
        exclude_allergens: list[str] | None = None,
        limit: Annotated[int, Field(ge=1, le=20)] = 10,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> SearchRestaurantsOutput:
        if min_rating is not None and not math.isfinite(min_rating):
            raise AppError(
                status_code=422,
                code="validation_error",
                message="min_rating must be finite",
            )
        auth = get_mcp_auth()
        filters = SearchFilters(
            query=query,
            cuisine=cuisine,
            veg_only=veg_only,
            jain_only=jain_only,
            min_rating=min_rating,
            max_price_paise=max_price_paise,
            min_spice=min_spice,
            spice=spice,
            max_eta_min=max_eta_min,
            exclude_allergens=tuple(exclude_allergens or ()),
            limit=limit,
            offset=offset,
        )
        db = get_session_factory()()
        try:
            result = service_search_restaurants(db, auth.user.id, filters)
            return SearchRestaurantsOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="get_menu",
        description=(
            "Fetch safe menu dishes for a restaurant in the authenticated user's profile "
            "city, plus hidden_count indicating how many dishes were hidden by diet, "
            "allergen, or availability rules without revealing hidden items. Optional "
            "spice (maximum 0-5), max_price_paise, and exclude_allergens only narrow "
            "results. Returns restaurant_not_found for unknown or cross-city restaurants."
        ),
    )
    def get_menu(
        restaurant_id: Annotated[str, Field(min_length=1, max_length=8)],
        spice: Annotated[int | None, Field(ge=0, le=5)] = None,
        max_price_paise: Annotated[int | None, Field(gt=0)] = None,
        exclude_allergens: list[str] | None = None,
    ) -> MenuOutput:
        auth = get_mcp_auth()
        filters = MenuFilters(
            spice=spice,
            max_price_paise=max_price_paise,
            exclude_allergens=tuple(exclude_allergens or ()),
        )
        db = get_session_factory()()
        try:
            result = service_get_menu(db, auth.user.id, restaurant_id, filters)
            return MenuOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="add_to_cart",
        description=(
            "Set a dish to an absolute quantity (0-20; 0 removes the dish) in the "
            "authenticated user's active cart. Never increments, so retries are safe. "
            "Supports atomic replacement via replace_dish_id, switching restaurants via "
            "clear_cart=true, optimistic locking via expected_version, and persistent "
            "tightening-only exclude_allergens. All diet, allergen, availability, open-"
            "restaurant, and budget guardrails are enforced before changing the cart."
        ),
    )
    def add_to_cart(
        dish_id: Annotated[str, Field(min_length=1, max_length=8)],
        quantity: Annotated[int, Field(ge=0, le=20)],
        replace_dish_id: Annotated[str | None, Field(min_length=1, max_length=8)] = None,
        clear_cart: bool = False,
        exclude_allergens: list[str] | None = None,
        expected_version: Annotated[int | None, Field(ge=1)] = None,
    ) -> CartOutput:
        if isinstance(quantity, bool):
            raise AppError(
                status_code=422,
                code="INVALID_QUANTITY",
                message="Quantity must be an integer between 0 and 20",
            )
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = set_item(
                db,
                auth.user.id,
                dish_id,
                quantity,
                replace_dish_id=replace_dish_id,
                clear_cart=clear_cart,
                exclude_allergens=tuple(exclude_allergens or ()),
                expected_version=expected_version,
            )
            return CartOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="view_cart",
        description=(
            "Return the authenticated user's active cart (or an empty cart if none), "
            "including items, total_paise, estimated delivery eta_min, needs_high_value_ack "
            "(true above Rs 2,000), and live guardrail warnings if the profile or menu "
            "changed since items were added. Does not modify the cart."
        ),
    )
    def view_cart() -> CartOutput:
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = service_view_cart(db, auth.user.id)
            return CartOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="preview_order",
        description=(
            "Validate the authenticated user's active cart against current prices, "
            "restaurant status, diet, allergen, and budget rules, revoke older unconsumed "
            "confirmations, and issue a 5-minute single-use confirmation_id with "
            "expires_at, items, total_paise, eta_min, high_value (above Rs 2,000), and "
            "a plain-text summary. Always call this and share the summary with the user "
            "before calling place_order."
        ),
    )
    def preview_order(address_id: str | None = None) -> OrderPreviewOutput:
        parsed_address_id = (
            _parse_uuid(address_id, "address_id") if address_id is not None else None
        )
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = service_preview_order(
                db,
                auth.user.id,
                address_id=parsed_address_id,
            )
            return OrderPreviewOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="place_order",
        description=(
            "Place an order atomically using the single-use confirmation_id returned by "
            "preview_order. Requires the confirmation_id from preview_order, and the user "
            "must have agreed to the previewed cart first. Re-checks cart version, current "
            "prices, restaurant open status, diet, allergens, and budget. Orders above "
            "Rs 2,000 (200000 paise) require high_value_ack_paise to equal the exact "
            "total_paise; Genie-token orders also require explicit web-UI approval."
        ),
    )
    def place_order(
        confirmation_id: str,
        high_value_ack_paise: Annotated[int | None, Field(gt=0)] = None,
    ) -> OrderOutput:
        if isinstance(high_value_ack_paise, bool):
            raise AppError(
                status_code=422,
                code="validation_error",
                message="high_value_ack_paise must be a positive integer",
            )
        parsed_confirmation_id = _parse_uuid(confirmation_id, "confirmation_id")
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = service_place_order(
                db,
                auth.user.id,
                parsed_confirmation_id,
                high_value_ack_paise=high_value_ack_paise,
                client_kind=auth.client_kind,
            )
            return OrderOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="track_order",
        description=(
            "Return status, persisted transition history, items, total_paise, and "
            "remaining estimated eta_min for one of the authenticated user's orders "
            "(or their latest order when order_id is omitted). Advances simulated order "
            "status lazily in order."
        ),
    )
    def track_order(order_id: str | None = None) -> OrderOutput:
        parsed_order_id = (
            _parse_uuid(order_id, "order_id") if order_id is not None else None
        )
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = service_track_order(db, auth.user.id, order_id=parsed_order_id)
            return OrderOutput.model_validate(result)
        finally:
            db.close()

    @mcp.tool(
        name="cancel_order",
        description=(
            "Cancel an order owned by the authenticated user while its status is PLACED "
            "or ACCEPTED. Repeating cancel on an already cancelled order returns the "
            "cancelled order. Orders in PREPARING, OUT_FOR_DELIVERY, or DELIVERED return "
            "NOT_CANCELLABLE."
        ),
    )
    def cancel_order(
        order_id: str,
        reason: Annotated[str | None, Field(max_length=255)] = None,
    ) -> OrderOutput:
        parsed_order_id = _parse_uuid(order_id, "order_id")
        auth = get_mcp_auth()
        db = get_session_factory()()
        try:
            result = service_cancel_order(
                db,
                auth.user.id,
                parsed_order_id,
                reason=reason,
            )
            return OrderOutput.model_validate(result)
        finally:
            db.close()


def _install_error_handler(mcp: FastMCP) -> None:
    """Return structured JSON CallToolResult(isError=True) for AppError/validation failures."""

    async def _wrapped_call_tool(name: str, arguments: dict[str, Any]) -> Any:
        try:
            context = mcp.get_context()
            return await mcp._tool_manager.call_tool(
                name,
                arguments,
                context=context,
                convert_result=True,
            )
        except ToolError as exc:
            cause = exc.__cause__
            if isinstance(cause, AppError):
                return _error_result(
                    code=cause.code,
                    message=cause.message,
                    details=cause.details,
                    retryable=_is_retryable(cause),
                )
            if isinstance(cause, ValidationError):
                # Omit raw input values so invalid data is never echoed back.
                details = [
                    {
                        "loc": list(err.get("loc", ())),
                        "msg": err.get("msg", ""),
                        "type": err.get("type", ""),
                    }
                    for err in cause.errors()
                ]
                return _error_result(
                    code="validation_error",
                    message="Invalid tool arguments",
                    details=details,
                    retryable=False,
                )
            return _error_result(
                code="tool_error",
                message=str(exc),
                details=None,
                retryable=False,
            )
        except AppError as exc:
            return _error_result(
                code=exc.code,
                message=exc.message,
                details=exc.details,
                retryable=_is_retryable(exc),
            )
        except Exception:
            return _error_result(
                code="internal_error",
                message="Internal server error",
                details=None,
                retryable=False,
            )

    # Replace FastMCP's default handler registered during __init__._setup_handlers().
    mcp._mcp_server.call_tool(validate_input=False)(_wrapped_call_tool)


def _create_mcp_instance() -> tuple[FastMCP, ASGIApp]:
    """Create a fresh stateless FastMCP server and auth-wrapped Streamable HTTP ASGI app."""
    mcp = FastMCP(
        name="Twiggy Genie",
        instructions=(
            "Use these tools to search safe restaurants and menus, manage the user's "
            "cart, preview orders, place confirmed orders, and track or cancel orders. "
            "Never call place_order without first calling preview_order and obtaining "
            "the user's agreement to the previewed cart."
        ),
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        # Disabled so Render's *.onrender.com Host header and TestClient work;
        # all /mcp requests require bearer-token authentication via MCPAuthMiddleware.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    _register_tools(mcp)
    _install_error_handler(mcp)

    # Calling streamable_http_app() lazily creates mcp.session_manager.
    mcp.streamable_http_app()
    asgi_app = MCPAuthMiddleware(StreamableHTTPASGIApp(mcp.session_manager))
    return mcp, asgi_app


class MCPMount:
    """ASGI wrapper supporting single-run production and repeated TestClient lifespans.

    StreamableHTTPSessionManager.run() is single-use per instance; recreating
    the FastMCP instance on subsequent lifespan entries keeps module-level
    TestClient restarts working without touching private SDK attributes.
    """

    def __init__(self) -> None:
        self._mcp, self._asgi = _create_mcp_instance()
        self._started = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._asgi(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        if self._started:
            self._mcp, self._asgi = _create_mcp_instance()
        self._started = True
        async with self._mcp.session_manager.run():
            yield


def build_mcp_app() -> MCPMount:
    """Build the stateless Streamable HTTP MCP mount."""
    return MCPMount()
