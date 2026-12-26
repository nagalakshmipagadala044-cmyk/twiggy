"""Typed Pydantic output models for the eight Twiggy Genie MCP tools."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class DishPreviewModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    price_paise: int
    veg_type: str
    spice_level: int
    prep_minutes: int


class RestaurantSearchItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    eta_min: int
    dishes: list[DishPreviewModel]


class SearchRestaurantsOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    restaurants: list[RestaurantSearchItemModel]
    total: int
    limit: int
    offset: int


class MenuDishItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    price_paise: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    rating: float
    eta_min: int


class MenuOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    restaurant_id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    dishes: list[MenuDishItemModel]
    hidden_count: int


class CartItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    spice_level: int


class CartWarningModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reason: str
    detail: str
    dish_id: str | None = None


class CartOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    cart_id: uuid.UUID | None
    version: int
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartItemModel]
    total_paise: int
    eta_min: int | None
    needs_high_value_ack: bool
    warnings: list[CartWarningModel]


class PreviewItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


class OrderPreviewOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    confirmation_id: uuid.UUID
    expires_at: datetime
    items: list[PreviewItemModel]
    total_paise: int
    eta_min: int
    high_value: bool
    summary: str


class OrderHistoryModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    at: datetime
    actor: str


class OrderItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


class OrderOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: uuid.UUID
    status: str
    history: list[OrderHistoryModel]
    items: list[OrderItemModel]
    total_paise: int
    eta_min: int
