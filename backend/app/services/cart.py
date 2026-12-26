"""Cart service layer shared by REST endpoints and future MCP tools."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.allergens import normalize_allergens
from app.errors import AppError
from app.eta import eta_for_cart, haversine_km
from app.guardrails.policy import (
    DishFacts,
    RestaurantFacts,
    SessionRules,
    UserRules,
    check_cart,
)
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.commerce import Cart, CartItem
from app.models.identity import Address, User, UserAllergen, UserProfile


@dataclass(frozen=True)
class CartItemView:
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    spice_level: int


@dataclass(frozen=True)
class CartWarning:
    reason: str
    detail: str
    dish_id: str | None = None


@dataclass(frozen=True)
class CartResult:
    cart_id: uuid.UUID | None
    version: int
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartItemView]
    total_paise: int
    eta_min: int | None
    needs_high_value_ack: bool
    warnings: list[CartWarning]


def _empty_cart_result(cart: Cart | None = None) -> CartResult:
    return CartResult(
        cart_id=cart.id if cart is not None else None,
        version=cart.version if cart is not None else 0,
        restaurant_id=None,
        restaurant_name=None,
        items=[],
        total_paise=0,
        eta_min=None,
        needs_high_value_ack=False,
        warnings=[],
    )


def _parse_session_rules(raw: object) -> SessionRules:
    data = raw if isinstance(raw, dict) else {}
    extra = data.get("extra_allergens") or ()
    max_budget = data.get("max_budget_paise")
    return SessionRules(
        extra_allergens=frozenset(extra),
        max_budget_paise=(
            max_budget
            if isinstance(max_budget, int) and not isinstance(max_budget, bool)
            else None
        ),
    )


def _serialize_session_rules(rules: SessionRules) -> dict[str, object]:
    payload: dict[str, object] = {}
    if rules.extra_allergens:
        payload["extra_allergens"] = sorted(rules.extra_allergens)
    if rules.max_budget_paise is not None:
        payload["max_budget_paise"] = rules.max_budget_paise
    return payload


def _normalize_exclude_allergens(values: tuple[str, ...] | list[str]) -> frozenset[str]:
    if not values:
        return frozenset()
    try:
        return frozenset(normalize_allergens(list(values)))
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code="validation_error",
            message=str(exc),
        ) from None


def _load_user_context(
    db: Session,
    user_id: uuid.UUID,
) -> tuple[UserRules, tuple[float, float] | None]:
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

    user_rules = UserRules(
        diet=row.diet,
        allergens=frozenset(row.allergens or ()),
        budget_paise=row.budget_paise,
    )
    address_coords = (
        (row.addr_lat, row.addr_lng)
        if row.addr_lat is not None and row.addr_lng is not None
        else None
    )
    return user_rules, address_coords


def _load_dishes(
    db: Session,
    dish_ids: set[str],
) -> dict[str, object]:
    """Load safe dish and restaurant columns plus allergens in one DB round-trip.

    Restaurant.description and is_suspicious are never selected.
    """
    if not dish_ids:
        return {}

    dish_allergens_sq = (
        select(func.array_agg(DishAllergen.allergen))
        .where(DishAllergen.dish_id == Dish.id)
        .scalar_subquery()
    )
    rows = db.execute(
        select(
            Dish.id,
            Dish.restaurant_id,
            Dish.name,
            Dish.veg_type,
            Dish.jain_friendly,
            Dish.spice_level,
            Dish.price_paise,
            Dish.prep_minutes,
            Dish.is_available,
            Dish.allergen_status,
            dish_allergens_sq.label("allergens"),
            Restaurant.name.label("restaurant_name"),
            Restaurant.lat.label("restaurant_lat"),
            Restaurant.lng.label("restaurant_lng"),
            Restaurant.is_open.label("restaurant_is_open"),
        )
        .select_from(Dish)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Dish.id.in_(sorted(dish_ids)))
    ).all()
    return {row.id: row for row in rows}


def _to_dish_facts(row: object) -> DishFacts:
    return DishFacts(
        id=row.id,
        restaurant_id=row.restaurant_id,
        name=row.name,
        veg_type=row.veg_type,
        jain_friendly=bool(row.jain_friendly),
        allergens=frozenset(row.allergens or ()),
        allergen_status=row.allergen_status,
        price_paise=row.price_paise,
        is_available=bool(row.is_available),
    )


def _to_restaurant_facts(row: object) -> RestaurantFacts:
    return RestaurantFacts(
        id=row.restaurant_id,
        is_open=bool(row.restaurant_is_open),
    )


def _build_cart_result(
    cart: Cart,
    item_quantities: dict[str, int],
    dish_rows: dict[str, object],
    user_rules: UserRules,
    session_rules: SessionRules,
    address_coords: tuple[float, float] | None,
    *,
    include_warnings: bool,
) -> CartResult:
    if not item_quantities:
        return _empty_cart_result(cart)

    lines: list[tuple[DishFacts, int]] = []
    items: list[CartItemView] = []
    prep_minutes_list: list[int] = []
    anchor_row = None

    for dish_id, quantity in item_quantities.items():
        row = dish_rows[dish_id]
        if anchor_row is None or (
            cart.restaurant_id is not None and row.restaurant_id == cart.restaurant_id
        ):
            anchor_row = row
        lines.append((_to_dish_facts(row), quantity))
        items.append(
            CartItemView(
                dish_id=row.id,
                name=row.name,
                quantity=quantity,
                unit_price_paise=row.price_paise,
                line_total_paise=row.price_paise * quantity,
                veg_type=row.veg_type,
                spice_level=row.spice_level,
            )
        )
        prep_minutes_list.append(row.prep_minutes)

    assert anchor_row is not None
    restaurant_facts = _to_restaurant_facts(anchor_row)
    check = check_cart(user_rules, session_rules, lines, restaurant_facts)

    distance_km = (
        haversine_km(
            address_coords[0],
            address_coords[1],
            anchor_row.restaurant_lat,
            anchor_row.restaurant_lng,
        )
        if address_coords is not None
        else None
    )
    items.sort(key=lambda item: (item.name, item.dish_id))
    warnings = (
        [
            CartWarning(
                reason=v.reason.value,
                detail=v.detail,
                dish_id=v.dish_id,
            )
            for v in check.violations
        ]
        if include_warnings
        else []
    )

    return CartResult(
        cart_id=cart.id,
        version=cart.version,
        restaurant_id=anchor_row.restaurant_id,
        restaurant_name=anchor_row.restaurant_name,
        items=items,
        total_paise=check.total_paise,
        eta_min=eta_for_cart(prep_minutes_list, distance_km),
        needs_high_value_ack=check.needs_high_value_ack,
        warnings=warnings,
    )


def _get_or_create_locked_cart(db: Session, user_id: uuid.UUID) -> Cart:
    # Lock the owning user row so concurrent first-time cart creation cannot race.
    db.execute(select(User.id).where(User.id == user_id).with_for_update())
    cart = db.scalar(
        select(Cart)
        .where(Cart.user_id == user_id, Cart.status == "active")
        .with_for_update()
    )
    if cart is not None:
        return cart

    cart = Cart(
        id=uuid.uuid4(),
        user_id=user_id,
        restaurant_id=None,
        version=1,
        status="active",
        session_rules={},
    )
    db.add(cart)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        cart = db.scalar(
            select(Cart)
            .where(Cart.user_id == user_id, Cart.status == "active")
            .with_for_update()
        )
        if cart is None:
            raise
    return cart


def view_cart(db: Session, user_id: uuid.UUID) -> CartResult:
    """Return the user's active cart (or an empty cart) with live guardrail warnings."""
    user_rules, address_coords = _load_user_context(db, user_id)
    cart = db.scalar(
        select(Cart).where(Cart.user_id == user_id, Cart.status == "active")
    )
    if cart is None:
        return _empty_cart_result()

    existing_items = db.scalars(
        select(CartItem).where(CartItem.cart_id == cart.id)
    ).all()
    if not existing_items:
        return _empty_cart_result(cart)

    item_quantities = {item.dish_id: item.quantity for item in existing_items}
    dish_rows = _load_dishes(db, set(item_quantities.keys()))
    session_rules = _parse_session_rules(cart.session_rules)
    return _build_cart_result(
        cart,
        item_quantities,
        dish_rows,
        user_rules,
        session_rules,
        address_coords,
        include_warnings=True,
    )


def set_item(
    db: Session,
    user_id: uuid.UUID,
    dish_id: str,
    quantity: int,
    *,
    replace_dish_id: str | None = None,
    clear_cart: bool = False,
    exclude_allergens: tuple[str, ...] | list[str] = (),
    expected_version: int | None = None,
) -> CartResult:
    """Set an absolute item quantity (0 removes) with full guardrail checks and locking."""
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not (0 <= quantity <= 20):
        raise AppError(
            status_code=422,
            code="INVALID_QUANTITY",
            message="Quantity must be an integer between 0 and 20",
        )
    if expected_version is not None and (
        isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 1
    ):
        raise AppError(
            status_code=422,
            code="validation_error",
            message="expected_version must be a positive integer",
        )

    extra_allergens = _normalize_exclude_allergens(exclude_allergens)
    user_rules, address_coords = _load_user_context(db, user_id)

    try:
        cart = _get_or_create_locked_cart(db, user_id)
        if expected_version is not None and cart.version != expected_version:
            raise AppError(
                status_code=409,
                code="VERSION_CONFLICT",
                message="Cart version conflict",
                details={
                    "expected_version": expected_version,
                    "current_version": cart.version,
                },
            )

        existing_items = db.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id)
        ).all()
        current_quantities = {item.dish_id: item.quantity for item in existing_items}
        current_items_by_dish = {item.dish_id: item for item in existing_items}

        # Load current cart dishes and the target dish in one query.
        needed_dish_ids = set(current_quantities.keys()) | {dish_id}
        dish_rows = _load_dishes(db, needed_dish_ids)
        if dish_id not in dish_rows:
            raise AppError(
                status_code=404,
                code="dish_not_found",
                message="Dish not found",
            )

        current_session_rules = _parse_session_rules(cart.session_rules)
        merged_session_rules = SessionRules(
            extra_allergens=current_session_rules.extra_allergens | extra_allergens,
            max_budget_paise=current_session_rules.max_budget_paise,
        )

        # Build the would-be cart state without mutating database rows yet.
        would_be_quantities: dict[str, int] = (
            {} if clear_cart else dict(current_quantities)
        )
        if replace_dish_id is not None:
            would_be_quantities.pop(replace_dish_id, None)

        remaining_existing_ids = list(would_be_quantities.keys())
        if quantity == 0:
            would_be_quantities.pop(dish_id, None)
        else:
            would_be_quantities[dish_id] = quantity

        # Determine the anchor restaurant for check_cart:
        # keep the existing cart's restaurant if any prior item remains so
        # policy.check_cart reports DIFFERENT_RESTAURANT when mixing restaurants.
        if would_be_quantities:
            if remaining_existing_ids:
                anchor_row = dish_rows[remaining_existing_ids[0]]
            else:
                anchor_row = dish_rows[next(iter(would_be_quantities.keys()))]
            restaurant_facts = _to_restaurant_facts(anchor_row)
            lines = [
                (_to_dish_facts(dish_rows[did]), qty)
                for did, qty in would_be_quantities.items()
            ]
            check = check_cart(user_rules, merged_session_rules, lines, restaurant_facts)
            if not check.ok:
                first = check.violations[0]
                raise AppError(
                    status_code=422,
                    code=first.reason.value,
                    message=first.detail,
                    details=[
                        {
                            "reason": v.reason.value,
                            "detail": v.detail,
                            "dish_id": v.dish_id,
                        }
                        for v in check.violations
                    ],
                )
            new_restaurant_id = anchor_row.restaurant_id
        else:
            new_restaurant_id = None

        items_changed = would_be_quantities != current_quantities
        rules_changed = (
            merged_session_rules.extra_allergens != current_session_rules.extra_allergens
        )
        restaurant_changed = new_restaurant_id != cart.restaurant_id
        if not (items_changed or rules_changed or restaurant_changed):
            result = _build_cart_result(
                cart,
                current_quantities,
                dish_rows,
                user_rules,
                current_session_rules,
                address_coords,
                include_warnings=False,
            )
            db.commit()
            return result

        # Persist only after check_cart passes.
        removed_ids = set(current_quantities.keys()) - set(would_be_quantities.keys())
        if removed_ids:
            db.execute(
                delete(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.dish_id.in_(sorted(removed_ids)),
                )
            )
        for did, qty in would_be_quantities.items():
            existing_item = current_items_by_dish.get(did)
            if existing_item is None:
                db.add(
                    CartItem(
                        id=uuid.uuid4(),
                        cart_id=cart.id,
                        dish_id=did,
                        quantity=qty,
                    )
                )
            elif existing_item.quantity != qty:
                existing_item.quantity = qty

        cart.restaurant_id = new_restaurant_id
        cart.session_rules = _serialize_session_rules(merged_session_rules)
        cart.version += 1

        result = _build_cart_result(
            cart,
            would_be_quantities,
            dish_rows,
            user_rules,
            merged_session_rules,
            address_coords,
            include_warnings=False,
        )
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def clear_cart(db: Session, user_id: uuid.UUID) -> CartResult:
    """Empty the user's active cart and increment its version."""
    try:
        db.execute(select(User.id).where(User.id == user_id).with_for_update())
        cart = db.scalar(
            select(Cart)
            .where(Cart.user_id == user_id, Cart.status == "active")
            .with_for_update()
        )
        if cart is None:
            db.commit()
            return _empty_cart_result()

        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        cart.version += 1
        result = _empty_cart_result(cart)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
