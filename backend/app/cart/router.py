"""Thin REST routes for cart operations."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.models.identity import User
from app.services.cart import clear_cart, set_item, view_cart

router = APIRouter(prefix="/api/cart", tags=["cart"])


class SetCartItemRequest(BaseModel):
    dish_id: str = Field(min_length=1, max_length=8)
    quantity: int = Field(ge=0, le=20)
    replace_dish_id: str | None = Field(default=None, min_length=1, max_length=8)
    clear_cart: bool = False
    exclude_allergens: list[str] = Field(default_factory=list)
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("quantity", mode="before")
    @classmethod
    def _reject_bool_quantity(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("quantity must be an integer between 0 and 20")
        return value

    @field_validator("clear_cart", mode="before")
    @classmethod
    def _require_bool_clear_cart(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise ValueError("clear_cart must be a boolean")
        return value

    @field_validator("expected_version", mode="before")
    @classmethod
    def _reject_bool_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("expected_version must be a positive integer")
        return value


class CartItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    spice_level: int


class CartWarningResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reason: str
    detail: str
    dish_id: str | None = None


class CartResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    cart_id: uuid.UUID | None
    version: int
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartItemResponse]
    total_paise: int
    eta_min: int | None
    needs_high_value_ack: bool
    warnings: list[CartWarningResponse]


@router.get("", response_model=CartResponse)
def get_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Return the authenticated user's active cart with live guardrail warnings."""
    result = view_cart(db, current_user.id)
    return CartResponse.model_validate(result)


@router.put("/items", response_model=CartResponse)
def put_cart_item(
    payload: SetCartItemRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Set a dish quantity in the authenticated user's cart."""
    result = set_item(
        db,
        current_user.id,
        payload.dish_id,
        payload.quantity,
        replace_dish_id=payload.replace_dish_id,
        clear_cart=payload.clear_cart,
        exclude_allergens=tuple(payload.exclude_allergens),
        expected_version=payload.expected_version,
    )
    return CartResponse.model_validate(result)


@router.delete("", response_model=CartResponse)
def delete_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Clear the authenticated user's active cart."""
    result = clear_cart(db, current_user.id)
    return CartResponse.model_validate(result)
