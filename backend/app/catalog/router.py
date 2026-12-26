"""Thin REST routes for restaurant search and menu browsing."""
from __future__ import annotations

import math

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.allergens import normalize_allergens
from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.errors import AppError
from app.models.identity import User
from app.profile.schemas import MAX_BUDGET_RUPEES
from app.services.catalog import (
    MenuFilters,
    SearchFilters,
    get_menu,
    search_restaurants,
)

router = APIRouter(prefix="/api/restaurants", tags=["catalog"])


class DishPreviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    price_paise: int
    veg_type: str
    spice_level: int
    prep_minutes: int


class RestaurantSearchItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    eta_min: int
    dishes: list[DishPreviewResponse]


class SearchRestaurantsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    restaurants: list[RestaurantSearchItemResponse]
    total: int
    limit: int
    offset: int


class MenuDishResponse(BaseModel):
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


class MenuResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    restaurant_id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    dishes: list[MenuDishResponse]
    hidden_count: int


def _parse_exclude_allergens(values: list[str]) -> tuple[str, ...]:
    raw_items = [
        part.strip()
        for entry in values
        for part in entry.split(",")
        if part.strip()
    ]
    if not raw_items:
        return ()
    try:
        return tuple(normalize_allergens(raw_items))
    except ValueError as exc:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="validation_error",
            message=str(exc),
        ) from None


@router.get("", response_model=SearchRestaurantsResponse)
def list_restaurants(
    query: str | None = Query(default=None, max_length=100),
    cuisine: str | None = Query(default=None, max_length=64),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_price: int | None = Query(default=None, gt=0, le=MAX_BUDGET_RUPEES),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, ge=0, le=1440),
    exclude_allergens: list[str] = Query(default_factory=list),
    include_closed: bool = Query(default=False),
    limit: int = Query(default=10, ge=1, le=20),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchRestaurantsResponse:
    """Search safe restaurants in the authenticated user's profile city."""
    if min_rating is not None and not math.isfinite(min_rating):
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="validation_error",
            message="min_rating must be finite",
        )

    filters = SearchFilters(
        query=query,
        cuisine=cuisine,
        veg_only=veg_only,
        jain_only=jain_only,
        min_rating=min_rating,
        max_price_paise=(max_price * 100) if max_price is not None else None,
        min_spice=min_spice,
        spice=spice,
        max_eta_min=max_eta_min,
        exclude_allergens=_parse_exclude_allergens(exclude_allergens),
        include_closed=include_closed,
        limit=limit,
        offset=offset,
    )
    result = search_restaurants(db, current_user.id, filters)
    return SearchRestaurantsResponse.model_validate(result)


@router.get("/{restaurant_id}/menu", response_model=MenuResponse)
def read_menu(
    restaurant_id: str,
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, gt=0, le=MAX_BUDGET_RUPEES),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, ge=0, le=1440),
    exclude_allergens: list[str] = Query(default_factory=list),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuResponse:
    """Return safe dishes for a restaurant plus the count hidden by safety rules."""
    filters = MenuFilters(
        veg_only=veg_only,
        jain_only=jain_only,
        max_price_paise=(max_price * 100) if max_price is not None else None,
        min_spice=min_spice,
        spice=spice,
        max_eta_min=max_eta_min,
        exclude_allergens=_parse_exclude_allergens(exclude_allergens),
    )
    result = get_menu(db, current_user.id, restaurant_id, filters)
    return MenuResponse.model_validate(result)
