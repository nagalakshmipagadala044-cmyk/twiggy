"""Catalog service layer shared by REST endpoints and future MCP tools."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select, true
from sqlalchemy.orm import Session

from app.allergens import normalize_allergens
from app.errors import AppError
from app.eta import eta_minutes, haversine_km
from app.guardrails.policy import (
    DishFacts,
    Reason,
    RestaurantFacts,
    SessionRules,
    UserRules,
    check_dish,
)
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.identity import Address, UserAllergen, UserProfile

MAX_MATCHING_DISHES_PER_RESTAURANT = 3


@dataclass(frozen=True)
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    jain_only: bool = False
    min_rating: float | None = None
    max_price_paise: int | None = None
    min_spice: int | None = None
    spice: int | None = None
    max_eta_min: int | None = None
    exclude_allergens: tuple[str, ...] = ()
    include_closed: bool = False
    limit: int = 10
    offset: int = 0


@dataclass(frozen=True)
class MenuFilters:
    veg_only: bool = False
    jain_only: bool = False
    max_price_paise: int | None = None
    min_spice: int | None = None
    spice: int | None = None
    max_eta_min: int | None = None
    exclude_allergens: tuple[str, ...] = ()


@dataclass(frozen=True)
class DishPreview:
    id: str
    name: str
    price_paise: int
    veg_type: str
    spice_level: int
    prep_minutes: int


@dataclass(frozen=True)
class RestaurantSearchItem:
    id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    eta_min: int
    dishes: list[DishPreview]


@dataclass(frozen=True)
class SearchResult:
    restaurants: list[RestaurantSearchItem]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class MenuDishItem:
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


@dataclass(frozen=True)
class MenuResult:
    restaurant_id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    dishes: list[MenuDishItem]
    hidden_count: int


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _load_user_context(
    db: Session,
    user_id: uuid.UUID,
    extra_allergens: tuple[str, ...],
    veg_only: bool,
    jain_only: bool,
) -> tuple[str, UserRules, SessionRules, tuple[float, float] | None]:
    if extra_allergens:
        try:
            normalized_extra = frozenset(normalize_allergens(list(extra_allergens)))
        except ValueError as exc:
            raise AppError(
                status_code=422,
                code="validation_error",
                message=str(exc),
            ) from None
    else:
        normalized_extra = frozenset()

    # Fetch profile, allergens, and default address in a single DB round-trip.
    allergens_sq = (
        select(func.array_agg(UserAllergen.allergen))
        .where(UserAllergen.user_id == UserProfile.user_id)
        .scalar_subquery()
    )
    default_addr_sq = (
        select(Address.lat, Address.lng)
        .where(Address.user_id == UserProfile.user_id)
        .order_by(Address.is_default.desc(), Address.id.asc())
        .limit(1)
        .lateral("default_addr")
    )
    row = db.execute(
        select(
            UserProfile.city,
            UserProfile.diet,
            UserProfile.budget_paise,
            allergens_sq.label("allergens"),
            default_addr_sq.c.lat.label("addr_lat"),
            default_addr_sq.c.lng.label("addr_lng"),
        )
        .select_from(UserProfile)
        .outerjoin(default_addr_sq, true())
        .where(UserProfile.user_id == user_id)
    ).first()
    if row is None:
        raise AppError(
            status_code=404,
            code="profile_not_found",
            message="Profile not found",
        )

    profile_allergens = frozenset(row.allergens or ())

    # Filter flags can only tighten the profile diet, never loosen it.
    effective_diet = row.diet
    if jain_only:
        effective_diet = "jain"
    elif veg_only and effective_diet != "jain":
        effective_diet = "veg"

    user_rules = UserRules(
        diet=effective_diet,
        allergens=profile_allergens,
        budget_paise=row.budget_paise,
    )
    session_rules = SessionRules(extra_allergens=normalized_extra)

    address_coords = (
        (row.addr_lat, row.addr_lng)
        if row.addr_lat is not None and row.addr_lng is not None
        else None
    )
    return row.city, user_rules, session_rules, address_coords


def _distance_to_restaurant(
    address_coords: tuple[float, float] | None,
    rest_lat: float,
    rest_lng: float,
) -> float | None:
    if address_coords is None:
        return None
    return haversine_km(address_coords[0], address_coords[1], rest_lat, rest_lng)


def _dish_allergens_subquery():
    return (
        select(func.array_agg(DishAllergen.allergen))
        .where(DishAllergen.dish_id == Dish.id)
        .scalar_subquery()
    )


def _validate_spice_range(min_spice: int | None, spice: int | None) -> None:
    if min_spice is not None and spice is not None and min_spice > spice:
        raise AppError(
            status_code=422,
            code="validation_error",
            message="min_spice must not be greater than spice",
        )


def search_restaurants(
    db: Session,
    user_id: uuid.UUID,
    filters: SearchFilters | None = None,
) -> SearchResult:
    """Search restaurants in the user's profile city, enforcing check_dish on every dish."""
    active_filters = filters or SearchFilters()
    _validate_spice_range(active_filters.min_spice, active_filters.spice)
    city, user_rules, session_rules, address_coords = _load_user_context(
        db,
        user_id=user_id,
        extra_allergens=active_filters.exclude_allergens,
        veg_only=active_filters.veg_only,
        jain_only=active_filters.jain_only,
    )

    # Fetch safe restaurant columns, dishes, and dish allergens in a single DB round-trip.
    # description and is_suspicious are never selected.
    dish_allergens_sq = _dish_allergens_subquery()
    stmt = (
        select(
            Restaurant.id,
            Restaurant.name,
            Restaurant.cuisine,
            Restaurant.lat,
            Restaurant.lng,
            Restaurant.rating,
            Restaurant.is_open,
            Dish.id.label("dish_id"),
            Dish.name.label("dish_name"),
            Dish.veg_type,
            Dish.jain_friendly,
            Dish.spice_level,
            Dish.price_paise,
            Dish.prep_minutes,
            Dish.is_available,
            Dish.rating.label("dish_rating"),
            Dish.allergen_status,
            dish_allergens_sq.label("dish_allergens"),
        )
        .select_from(Restaurant)
        .outerjoin(Dish, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.city == city)
    )

    if not active_filters.include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    if active_filters.query and active_filters.query.strip():
        pattern = f"%{_escape_like(active_filters.query.strip())}%"
        stmt = stmt.where(
            or_(
                Restaurant.name.ilike(pattern, escape="\\"),
                Restaurant.cuisine.ilike(pattern, escape="\\"),
                Dish.name.ilike(pattern, escape="\\"),
            )
        )

    if active_filters.cuisine and active_filters.cuisine.strip():
        cuisine_pattern = f"%{_escape_like(active_filters.cuisine.strip())}%"
        stmt = stmt.where(Restaurant.cuisine.ilike(cuisine_pattern, escape="\\"))

    if active_filters.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= active_filters.min_rating)

    restaurants_by_id: dict[str, object] = {}
    dishes_by_restaurant: dict[str, list[object]] = {}
    for row in db.execute(stmt).all():
        if row.id not in restaurants_by_id:
            restaurants_by_id[row.id] = row
        if row.dish_id is not None:
            dishes_by_restaurant.setdefault(row.id, []).append(row)

    matches: list[RestaurantSearchItem] = []
    for rest_id, rest in restaurants_by_id.items():
        restaurant_facts = RestaurantFacts(id=rest_id, is_open=bool(rest.is_open))
        distance_km = _distance_to_restaurant(address_coords, rest.lat, rest.lng)

        matching_dishes: list[tuple[object, int]] = []
        for dish in dishes_by_restaurant.get(rest_id, []):
            dish_allergens = sorted(dish.dish_allergens or ())
            dish_facts = DishFacts(
                id=dish.dish_id,
                restaurant_id=rest_id,
                name=dish.dish_name,
                veg_type=dish.veg_type,
                jain_friendly=bool(dish.jain_friendly),
                allergens=frozenset(dish_allergens),
                allergen_status=dish.allergen_status,
                price_paise=dish.price_paise,
                is_available=bool(dish.is_available),
            )
            violations = check_dish(
                user_rules, session_rules, dish_facts, restaurant_facts
            )
            if active_filters.include_closed:
                violations = [
                    v for v in violations if v.reason != Reason.RESTAURANT_CLOSED
                ]
            if violations:
                continue

            if (
                active_filters.max_price_paise is not None
                and dish.price_paise > active_filters.max_price_paise
            ):
                continue
            if (
                active_filters.min_spice is not None
                and dish.spice_level < active_filters.min_spice
            ):
                continue
            if (
                active_filters.spice is not None
                and dish.spice_level > active_filters.spice
            ):
                continue

            dish_eta = eta_minutes(dish.prep_minutes, distance_km)
            if (
                active_filters.max_eta_min is not None
                and dish_eta > active_filters.max_eta_min
            ):
                continue

            matching_dishes.append((dish, dish_eta))

        if not matching_dishes:
            continue

        matching_dishes.sort(
            key=lambda pair: (-float(pair[0].dish_rating), pair[0].price_paise, pair[0].dish_id)
        )
        rest_eta = min(dish_eta for _, dish_eta in matching_dishes)
        previews = [
            DishPreview(
                id=dish.dish_id,
                name=dish.dish_name,
                price_paise=dish.price_paise,
                veg_type=dish.veg_type,
                spice_level=dish.spice_level,
                prep_minutes=dish.prep_minutes,
            )
            for dish, _ in matching_dishes[:MAX_MATCHING_DISHES_PER_RESTAURANT]
        ]
        matches.append(
            RestaurantSearchItem(
                id=rest_id,
                name=rest.name,
                cuisine=rest.cuisine,
                rating=float(rest.rating),
                is_open=bool(rest.is_open),
                eta_min=rest_eta,
                dishes=previews,
            )
        )

    matches.sort(key=lambda item: (-item.rating, item.name, item.id))
    total = len(matches)
    page = matches[active_filters.offset : active_filters.offset + active_filters.limit]
    return SearchResult(
        restaurants=page,
        total=total,
        limit=active_filters.limit,
        offset=active_filters.offset,
    )


def get_menu(
    db: Session,
    user_id: uuid.UUID,
    restaurant_id: str,
    filters: MenuFilters | None = None,
) -> MenuResult:
    """Return dishes passing check_dish plus hidden_count without exposing unsafe items."""
    active_filters = filters or MenuFilters()
    _validate_spice_range(active_filters.min_spice, active_filters.spice)
    city, user_rules, session_rules, address_coords = _load_user_context(
        db,
        user_id=user_id,
        extra_allergens=active_filters.exclude_allergens,
        veg_only=active_filters.veg_only,
        jain_only=active_filters.jain_only,
    )

    # Fetch safe restaurant columns, dishes, and dish allergens in a single DB round-trip.
    # Filtering by city avoids loading dishes from another city and hides existence.
    # description and is_suspicious are never selected.
    dish_allergens_sq = _dish_allergens_subquery()
    rows = db.execute(
        select(
            Restaurant.id,
            Restaurant.name,
            Restaurant.city,
            Restaurant.cuisine,
            Restaurant.lat,
            Restaurant.lng,
            Restaurant.rating,
            Restaurant.is_open,
            Dish.id.label("dish_id"),
            Dish.name.label("dish_name"),
            Dish.veg_type,
            Dish.jain_friendly,
            Dish.spice_level,
            Dish.price_paise,
            Dish.prep_minutes,
            Dish.is_available,
            Dish.rating.label("dish_rating"),
            Dish.allergen_status,
            dish_allergens_sq.label("dish_allergens"),
        )
        .select_from(Restaurant)
        .outerjoin(Dish, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.id == restaurant_id, Restaurant.city == city)
    ).all()
    if not rows:
        raise AppError(
            status_code=404,
            code="restaurant_not_found",
            message="Restaurant not found",
        )

    rest = rows[0]
    restaurant_facts = RestaurantFacts(id=rest.id, is_open=bool(rest.is_open))
    distance_km = _distance_to_restaurant(address_coords, rest.lat, rest.lng)

    allowed: list[MenuDishItem] = []
    hidden_count = 0
    for dish in rows:
        if dish.dish_id is None:
            continue
        dish_allergens = sorted(dish.dish_allergens or ())
        dish_facts = DishFacts(
            id=dish.dish_id,
            restaurant_id=rest.id,
            name=dish.dish_name,
            veg_type=dish.veg_type,
            jain_friendly=bool(dish.jain_friendly),
            allergens=frozenset(dish_allergens),
            allergen_status=dish.allergen_status,
            price_paise=dish.price_paise,
            is_available=bool(dish.is_available),
        )
        violations = [
            v
            for v in check_dish(user_rules, session_rules, dish_facts, restaurant_facts)
            if v.reason != Reason.RESTAURANT_CLOSED
        ]
        if violations:
            hidden_count += 1
            continue

        if (
            active_filters.max_price_paise is not None
            and dish.price_paise > active_filters.max_price_paise
        ):
            continue
        if (
            active_filters.min_spice is not None
            and dish.spice_level < active_filters.min_spice
        ):
            continue
        if (
            active_filters.spice is not None
            and dish.spice_level > active_filters.spice
        ):
            continue

        dish_eta = eta_minutes(dish.prep_minutes, distance_km)
        if (
            active_filters.max_eta_min is not None
            and dish_eta > active_filters.max_eta_min
        ):
            continue

        allowed.append(
            MenuDishItem(
                id=dish.dish_id,
                name=dish.dish_name,
                price_paise=dish.price_paise,
                veg_type=dish.veg_type,
                jain_friendly=bool(dish.jain_friendly),
                spice_level=dish.spice_level,
                allergens=dish_allergens,
                prep_minutes=dish.prep_minutes,
                rating=float(dish.dish_rating),
                eta_min=dish_eta,
            )
        )

    allowed.sort(key=lambda item: (item.name, item.id))
    return MenuResult(
        restaurant_id=rest.id,
        name=rest.name,
        cuisine=rest.cuisine,
        rating=float(rest.rating),
        is_open=bool(rest.is_open),
        dishes=allowed,
        hidden_count=hidden_count,
    )
