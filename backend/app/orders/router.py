"""Thin REST routes for order preview, placement, approval, tracking, and cancellation."""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Body, Depends, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.auth.dependencies import AuthContext, get_auth_context, get_current_user
from app.db.session import get_db
from app.models.identity import User
from app.services.orders import (
    approve_confirmation,
    cancel_order,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])
confirmations_router = APIRouter(prefix="/api/confirmations", tags=["confirmations"])


class PreviewOrderRequest(BaseModel):
    address_id: uuid.UUID | None = None


class PreviewItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


class OrderPreviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    confirmation_id: uuid.UUID
    expires_at: datetime
    items: list[PreviewItemResponse]
    total_paise: int
    eta_min: int
    high_value: bool
    summary: str


class PlaceOrderRequest(BaseModel):
    confirmation_id: uuid.UUID
    high_value_ack_paise: int | None = Field(default=None, gt=0)

    @field_validator("high_value_ack_paise", mode="before")
    @classmethod
    def _reject_bool_ack(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("high_value_ack_paise must be an integer")
        return value


class CancelOrderRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=255)


class OrderHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    at: datetime
    actor: str


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: uuid.UUID
    status: str
    history: list[OrderHistoryResponse]
    items: list[OrderItemResponse]
    total_paise: int
    eta_min: int


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    confirmation_id: uuid.UUID
    approved_at: datetime


@router.post("/preview", response_model=OrderPreviewResponse)
def post_preview_order(
    payload: PreviewOrderRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    """Validate the active cart and return a 5-minute single-use confirmation."""
    address_id = payload.address_id if payload is not None else None
    result = preview_order(db, current_user.id, address_id=address_id)
    return OrderPreviewResponse.model_validate(result)


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def post_place_order(
    payload: PlaceOrderRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Place an order atomically using a confirmation issued by preview."""
    result = place_order(
        db,
        auth.user.id,
        payload.confirmation_id,
        high_value_ack_paise=payload.high_value_ack_paise,
        client_kind=auth.client_kind,
    )
    return OrderResponse.model_validate(result)


@router.get("", response_model=list[OrderResponse])
def get_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    """List the authenticated user's orders newest-first."""
    return [OrderResponse.model_validate(r) for r in list_orders(db, current_user.id)]


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Track an order owned by the authenticated user."""
    return OrderResponse.model_validate(track_order(db, current_user.id, order_id))


@router.post("/{order_id}/cancel", response_model=OrderResponse)
def post_cancel_order(
    order_id: uuid.UUID,
    payload: CancelOrderRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Cancel an order while PLACED or ACCEPTED."""
    reason = payload.reason if payload is not None else None
    return OrderResponse.model_validate(
        cancel_order(db, current_user.id, order_id, reason=reason)
    )


@confirmations_router.post(
    "/{confirmation_id}/approve",
    response_model=ApprovalResponse,
)
def post_approve_confirmation(
    confirmation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApprovalResponse:
    """Web-UI-only explicit approval endpoint (never exposed as an MCP tool)."""
    return ApprovalResponse.model_validate(
        approve_confirmation(db, current_user.id, confirmation_id)
    )
