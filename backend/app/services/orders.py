"""Orders service layer shared by REST endpoints and future MCP tools."""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AppError
from app.eta import eta_for_cart, haversine_km
from app.guardrails.policy import (
    HIGH_VALUE_THRESHOLD_PAISE,
    DishFacts,
    Reason,
    RestaurantFacts,
    SessionRules,
    UserRules,
    check_cart,
    high_value_ack_ok,
)
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.commerce import (
    Cart,
    CartItem,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
)
from app.models.identity import Address, UserAllergen, UserProfile

CONFIRMATION_TTL = timedelta(minutes=5)

# Lazy simulation schedule expressed in multiples of SIM_STEP_SECONDS (default 30 s):
# PLACED (0 s) -> ACCEPTED (30 s) -> PREPARING (90 s) -> OUT_FOR_DELIVERY (180 s) -> DELIVERED (300 s)
STATUS_SEQUENCE: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
STATUS_STEP_OFFSETS: tuple[int, ...] = (0, 1, 3, 6, 10)
TERMINAL_STATUSES: frozenset[str] = frozenset({"DELIVERED", "CANCELLED"})
CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})


@dataclass(frozen=True)
class PreviewItemView:
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


@dataclass(frozen=True)
class OrderPreviewResult:
    confirmation_id: uuid.UUID
    expires_at: datetime
    items: list[PreviewItemView]
    total_paise: int
    eta_min: int
    high_value: bool
    summary: str


@dataclass(frozen=True)
class ApprovalResult:
    confirmation_id: uuid.UUID
    approved_at: datetime


@dataclass(frozen=True)
class OrderItemView:
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


@dataclass(frozen=True)
class OrderHistoryEntry:
    from_status: str | None
    to_status: str
    at: datetime
    actor: str


@dataclass(frozen=True)
class OrderResult:
    order_id: uuid.UUID
    status: str
    history: list[OrderHistoryEntry]
    items: list[OrderItemView]
    total_paise: int
    eta_min: int


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _format_rupees(paise: int) -> str:
    rupees, rem = divmod(paise, 100)
    if rem == 0:
        return f"Rs {rupees}"
    return f"Rs {rupees}.{rem:02d}"


def compute_snapshot_hash(
    lines: list[tuple[str, int, int]],
    total_paise: int,
) -> str:
    """Compute SHA-256 hex digest over sorted (dish_id, quantity, unit_price_paise) and total."""
    canonical = {
        "items": [
            {"dish_id": dish_id, "quantity": qty, "unit_price_paise": unit_price}
            for dish_id, qty, unit_price in sorted(lines, key=lambda row: row[0])
        ],
        "total_paise": total_paise,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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


def _load_user_rules(db: Session, user_id: uuid.UUID) -> UserRules:
    allergens_sq = (
        select(func.array_agg(UserAllergen.allergen))
        .where(UserAllergen.user_id == UserProfile.user_id)
        .scalar_subquery()
    )
    row = db.execute(
        select(
            UserProfile.diet,
            UserProfile.budget_paise,
            allergens_sq.label("allergens"),
        )
        .select_from(UserProfile)
        .where(UserProfile.user_id == user_id)
    ).first()
    if row is None:
        raise AppError(
            status_code=404,
            code="profile_not_found",
            message="Profile not found",
        )
    return UserRules(
        diet=row.diet,
        allergens=frozenset(row.allergens or ()),
        budget_paise=row.budget_paise,
    )


def _resolve_address(
    db: Session,
    user_id: uuid.UUID,
    address_id: uuid.UUID | None,
) -> Address | None:
    if address_id is not None:
        address = db.scalar(
            select(Address).where(
                Address.id == address_id,
                Address.user_id == user_id,
            )
        )
        if address is None:
            raise AppError(
                status_code=404,
                code="address_not_found",
                message="Address not found",
            )
        return address
    return db.scalar(
        select(Address)
        .where(Address.user_id == user_id)
        .order_by(Address.is_default.desc(), Address.id.asc())
        .limit(1)
    )


def _load_dishes(db: Session, dish_ids: set[str]) -> dict[str, object]:
    """Load safe dish and restaurant columns plus allergens in one query.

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


def _raise_policy_error(violations: tuple) -> None:
    first = violations[0]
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
            for v in violations
        ],
    )


def _validate_cart_contents(
    cart: Cart,
    cart_items: list[CartItem],
    dish_rows: dict[str, object],
    user_rules: UserRules,
) -> tuple[object, list[tuple[DishFacts, int]], list[tuple[str, int, int]], list[int], object]:
    if not cart_items:
        _raise_policy_error(check_cart(user_rules, SessionRules(), [], RestaurantFacts(id="", is_open=False)).violations)

    session_rules = _parse_session_rules(cart.session_rules)
    lines: list[tuple[DishFacts, int]] = []
    hash_lines: list[tuple[str, int, int]] = []
    prep_minutes_list: list[int] = []
    anchor_row = None

    for item in cart_items:
        row = dish_rows.get(item.dish_id)
        if row is None:
            raise AppError(
                status_code=404,
                code="dish_not_found",
                message="Dish not found",
            )
        if anchor_row is None or (
            cart.restaurant_id is not None and row.restaurant_id == cart.restaurant_id
        ):
            anchor_row = row
        lines.append(
            (
                DishFacts(
                    id=row.id,
                    restaurant_id=row.restaurant_id,
                    name=row.name,
                    veg_type=row.veg_type,
                    jain_friendly=bool(row.jain_friendly),
                    allergens=frozenset(row.allergens or ()),
                    allergen_status=row.allergen_status,
                    price_paise=row.price_paise,
                    is_available=bool(row.is_available),
                ),
                item.quantity,
            )
        )
        hash_lines.append((row.id, item.quantity, row.price_paise))
        prep_minutes_list.append(row.prep_minutes)

    assert anchor_row is not None
    restaurant_facts = RestaurantFacts(
        id=anchor_row.restaurant_id,
        is_open=bool(anchor_row.restaurant_is_open),
    )
    check = check_cart(user_rules, session_rules, lines, restaurant_facts)
    return anchor_row, lines, hash_lines, prep_minutes_list, check


def _build_plain_summary(
    restaurant_name: str,
    items: list[PreviewItemView],
    total_paise: int,
    eta_min: int,
    high_value: bool,
) -> str:
    parts = [f"Order from {restaurant_name}:"]
    for item in items:
        parts.append(
            f"- {item.quantity} x {item.name} ({_format_rupees(item.line_total_paise)})"
        )
    parts.append(f"Total: {_format_rupees(total_paise)}. Estimated delivery: {eta_min} min.")
    if high_value:
        parts.append(
            f"High-value order (above {_format_rupees(HIGH_VALUE_THRESHOLD_PAISE)}): confirm exact total to place."
        )
    return "\n".join(parts)


def preview_order(
    db: Session,
    user_id: uuid.UUID,
    address_id: uuid.UUID | None = None,
) -> OrderPreviewResult:
    """Validate the active cart and issue a 5-minute single-use order confirmation."""
    user_rules = _load_user_rules(db, user_id)
    now = datetime.now(timezone.utc)

    try:
        cart = db.scalar(
            select(Cart)
            .where(Cart.user_id == user_id, Cart.status == "active")
            .with_for_update()
        )
        if cart is None:
            _raise_policy_error(
                check_cart(user_rules, SessionRules(), [], RestaurantFacts(id="", is_open=False)).violations
            )

        cart_items = list(
            db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
        )
        if not cart_items:
            _raise_policy_error(
                check_cart(user_rules, SessionRules(), [], RestaurantFacts(id="", is_open=False)).violations
            )

        address = _resolve_address(db, user_id, address_id)
        dish_rows = _load_dishes(db, {item.dish_id for item in cart_items})
        anchor_row, _, hash_lines, prep_minutes_list, check = _validate_cart_contents(
            cart, cart_items, dish_rows, user_rules
        )
        if not check.ok:
            _raise_policy_error(check.violations)

        # Revoke older unconsumed confirmations for this cart.
        revoked_at = now - timedelta(seconds=1)
        db.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.cart_id == cart.id,
                OrderConfirmation.consumed_at.is_(None),
                OrderConfirmation.expires_at > revoked_at,
            )
            .values(expires_at=revoked_at)
        )

        snapshot_hash = compute_snapshot_hash(hash_lines, check.total_paise)
        confirmation_id = uuid.uuid4()
        expires_at = now + CONFIRMATION_TTL
        db.add(
            OrderConfirmation(
                id=confirmation_id,
                user_id=user_id,
                cart_id=cart.id,
                cart_version=cart.version,
                total_paise=check.total_paise,
                snapshot_hash=snapshot_hash,
                address_id=address.id if address is not None else None,
                expires_at=expires_at,
                approved_at=None,
                consumed_at=None,
            )
        )

        distance_km = (
            haversine_km(
                address.lat,
                address.lng,
                anchor_row.restaurant_lat,
                anchor_row.restaurant_lng,
            )
            if address is not None
            else None
        )
        eta_min = eta_for_cart(prep_minutes_list, distance_km)
        preview_items = sorted(
            [
                PreviewItemView(
                    dish_id=dish_rows[item.dish_id].id,
                    name=dish_rows[item.dish_id].name,
                    quantity=item.quantity,
                    unit_price_paise=dish_rows[item.dish_id].price_paise,
                    line_total_paise=dish_rows[item.dish_id].price_paise * item.quantity,
                )
                for item in cart_items
            ],
            key=lambda view: (view.name, view.dish_id),
        )
        high_value = check.total_paise > HIGH_VALUE_THRESHOLD_PAISE
        summary = _build_plain_summary(
            anchor_row.restaurant_name,
            preview_items,
            check.total_paise,
            eta_min,
            high_value,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return OrderPreviewResult(
        confirmation_id=confirmation_id,
        expires_at=expires_at,
        items=preview_items,
        total_paise=check.total_paise,
        eta_min=eta_min,
        high_value=high_value,
        summary=summary,
    )


def approve_confirmation(
    db: Session,
    user_id: uuid.UUID,
    confirmation_id: uuid.UUID,
) -> ApprovalResult:
    """Record explicit web-UI approval on an unconsumed, unexpired confirmation."""
    now = datetime.now(timezone.utc)
    try:
        conf = db.scalar(
            select(OrderConfirmation)
            .where(OrderConfirmation.id == confirmation_id)
            .with_for_update()
        )
        if conf is None or conf.user_id != user_id:
            raise AppError(
                status_code=404,
                code="CONFIRMATION_REQUIRED",
                message="Order confirmation required",
            )
        if conf.consumed_at is not None:
            existing_order_id = db.scalar(
                select(Order.id).where(Order.confirmation_id == conf.id)
            )
            raise AppError(
                status_code=409,
                code="CONFIRMATION_USED",
                message="Order confirmation has already been used",
                details={"order_id": str(existing_order_id)} if existing_order_id else None,
            )
        if _utc(conf.expires_at) <= now:
            raise AppError(
                status_code=410,
                code="CONFIRMATION_EXPIRED",
                message="Order confirmation has expired",
            )
        if conf.approved_at is None:
            conf.approved_at = now
        approved_at = _utc(conf.approved_at)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return ApprovalResult(confirmation_id=confirmation_id, approved_at=approved_at)


def _raise_confirmation_used(db: Session, confirmation_id: uuid.UUID) -> None:
    existing_order_id = db.scalar(
        select(Order.id).where(Order.confirmation_id == confirmation_id)
    )
    raise AppError(
        status_code=409,
        code="CONFIRMATION_USED",
        message="Order confirmation has already been used",
        details={"order_id": str(existing_order_id)} if existing_order_id else None,
    )


def _advance_order_status(
    db: Session,
    order: Order,
    now: datetime,
    step_seconds: float,
) -> bool:
    """Persist any missed lazy status transitions in strict order. Returns True if changed."""
    if order.status in TERMINAL_STATUSES:
        return False

    created_at = _utc(order.created_at)
    elapsed = (now - created_at).total_seconds()
    current_idx = STATUS_SEQUENCE.index(order.status)
    target_idx = current_idx
    for idx in range(current_idx + 1, len(STATUS_SEQUENCE)):
        if elapsed >= STATUS_STEP_OFFSETS[idx] * step_seconds:
            target_idx = idx
        else:
            break

    if target_idx == current_idx:
        return False

    for idx in range(current_idx + 1, target_idx + 1):
        prev_status = STATUS_SEQUENCE[idx - 1]
        next_status = STATUS_SEQUENCE[idx]
        transition_at = created_at + timedelta(
            seconds=STATUS_STEP_OFFSETS[idx] * step_seconds
        )
        db.add(
            OrderStatusHistory(
                id=uuid.uuid4(),
                order_id=order.id,
                from_status=prev_status,
                to_status=next_status,
                at=transition_at,
                actor="system",
            )
        )
        order.status = next_status

    if order.status == "DELIVERED":
        order.next_transition_at = None
    else:
        next_idx = STATUS_SEQUENCE.index(order.status) + 1
        order.next_transition_at = created_at + timedelta(
            seconds=STATUS_STEP_OFFSETS[next_idx] * step_seconds
        )
    return True


def _compute_remaining_eta(
    db: Session,
    order: Order,
    items: list[OrderItem],
    now: datetime,
) -> int:
    if order.status in TERMINAL_STATUSES or not items:
        return 0

    dish_ids = sorted({item.dish_id for item in items})
    prep_rows = db.scalars(
        select(Dish.prep_minutes).where(Dish.id.in_(dish_ids))
    ).all()
    if not prep_rows:
        return 0

    distance_km: float | None = None
    snapshot = order.address_snapshot if isinstance(order.address_snapshot, dict) else {}
    if snapshot.get("lat") is not None and snapshot.get("lng") is not None:
        rest_coords = db.execute(
            select(Restaurant.lat, Restaurant.lng).where(
                Restaurant.id == order.restaurant_id
            )
        ).first()
        if rest_coords is not None:
            distance_km = haversine_km(
                float(snapshot["lat"]),
                float(snapshot["lng"]),
                rest_coords.lat,
                rest_coords.lng,
            )

    base_eta = eta_for_cart(list(prep_rows), distance_km)
    elapsed_minutes = max(0.0, (now - _utc(order.created_at)).total_seconds() / 60.0)
    return max(0, math.ceil(base_eta - elapsed_minutes))


def _build_order_result(
    db: Session,
    order: Order,
    now: datetime,
) -> OrderResult:
    items = list(
        db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.name_snapshot.asc(), OrderItem.dish_id.asc())
        ).all()
    )
    history_rows = list(
        db.scalars(
            select(OrderStatusHistory)
            .where(OrderStatusHistory.order_id == order.id)
            .order_by(OrderStatusHistory.at.asc(), OrderStatusHistory.id.asc())
        ).all()
    )
    eta_min = _compute_remaining_eta(db, order, items, now)
    return OrderResult(
        order_id=order.id,
        status=order.status,
        history=[
            OrderHistoryEntry(
                from_status=h.from_status,
                to_status=h.to_status,
                at=_utc(h.at),
                actor=h.actor,
            )
            for h in history_rows
        ],
        items=[
            OrderItemView(
                dish_id=item.dish_id,
                name=item.name_snapshot,
                quantity=item.quantity,
                unit_price_paise=item.unit_price_paise,
                line_total_paise=item.unit_price_paise * item.quantity,
            )
            for item in items
        ],
        total_paise=order.total_paise,
        eta_min=eta_min,
    )


def place_order(
    db: Session,
    user_id: uuid.UUID,
    confirmation_id: uuid.UUID,
    *,
    high_value_ack_paise: int | None = None,
    client_kind: str = "web",
) -> OrderResult:
    """Place an order atomically from an unexpired, unconsumed, matching confirmation."""
    now = datetime.now(timezone.utc)
    step_seconds = get_settings().sim_step_seconds

    try:
        conf = db.scalar(
            select(OrderConfirmation)
            .where(OrderConfirmation.id == confirmation_id)
            .with_for_update()
        )
        if conf is None or conf.user_id != user_id:
            raise AppError(
                status_code=404,
                code="CONFIRMATION_REQUIRED",
                message="Order confirmation required",
            )
        if conf.consumed_at is not None:
            _raise_confirmation_used(db, conf.id)

        cart = db.scalar(
            select(Cart)
            .where(Cart.id == conf.cart_id, Cart.user_id == user_id)
            .with_for_update()
        )
        if _utc(conf.expires_at) <= now:
            raise AppError(
                status_code=410,
                code="CONFIRMATION_EXPIRED",
                message="Order confirmation has expired",
            )
        if cart is None or cart.status != "active" or cart.version != conf.cart_version:
            raise AppError(
                status_code=409,
                code="CONFIRMATION_STALE",
                message="Cart changed since order preview",
            )

        cart_items = list(
            db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
        )
        if not cart_items:
            raise AppError(
                status_code=409,
                code="CONFIRMATION_STALE",
                message="Cart changed since order preview",
            )

        user_rules = _load_user_rules(db, user_id)
        dish_rows = _load_dishes(db, {item.dish_id for item in cart_items})
        anchor_row, _, hash_lines, _, check = _validate_cart_contents(
            cart, cart_items, dish_rows, user_rules
        )

        recomputed_hash = compute_snapshot_hash(hash_lines, check.total_paise)
        if recomputed_hash != conf.snapshot_hash or check.total_paise != conf.total_paise:
            raise AppError(
                status_code=409,
                code="CONFIRMATION_STALE",
                message="Cart or prices changed since order preview",
            )

        if not check.ok:
            _raise_policy_error(check.violations)

        if not high_value_ack_ok(check.total_paise, high_value_ack_paise):
            raise AppError(
                status_code=422,
                code=Reason.HIGH_VALUE_ACK_REQUIRED.value,
                message=(
                    f"Order total {check.total_paise} paise exceeds "
                    f"{HIGH_VALUE_THRESHOLD_PAISE} paise; confirm exact total"
                ),
                details={"total_paise": check.total_paise},
            )

        if client_kind == "genie" and conf.approved_at is None:
            raise AppError(
                status_code=403,
                code="APPROVAL_REQUIRED",
                message="Order requires explicit user approval before placement",
            )

        address_snapshot: dict[str, object] = {}
        if conf.address_id is not None:
            address = db.scalar(
                select(Address).where(
                    Address.id == conf.address_id,
                    Address.user_id == user_id,
                )
            )
            if address is not None:
                address_snapshot = {
                    "id": str(address.id),
                    "city": address.city,
                    "lat": address.lat,
                    "lng": address.lng,
                }

        order_id = uuid.uuid4()
        order = Order(
            id=order_id,
            user_id=user_id,
            restaurant_id=anchor_row.restaurant_id,
            confirmation_id=conf.id,
            status="PLACED",
            total_paise=check.total_paise,
            address_snapshot=address_snapshot,
            next_transition_at=now + timedelta(seconds=step_seconds),
            created_at=now,
        )
        db.add(order)
        db.flush()

        for item in cart_items:
            row = dish_rows[item.dish_id]
            db.add(
                OrderItem(
                    id=uuid.uuid4(),
                    order_id=order_id,
                    dish_id=row.id,
                    name_snapshot=row.name,
                    unit_price_paise=row.price_paise,
                    quantity=item.quantity,
                )
            )

        db.add(
            OrderStatusHistory(
                id=uuid.uuid4(),
                order_id=order_id,
                from_status=None,
                to_status="PLACED",
                at=now,
                actor=client_kind if len(client_kind) <= 16 else "user",
            )
        )
        conf.consumed_at = now
        cart.status = "ordered"
        db.flush()

        result = _build_order_result(db, order, now)
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        _raise_confirmation_used(db, confirmation_id)
        raise
    except Exception:
        db.rollback()
        raise


def list_orders(
    db: Session,
    user_id: uuid.UUID,
) -> list[OrderResult]:
    """List the authenticated user's orders newest-first, advancing lazy statuses."""
    now = datetime.now(timezone.utc)
    step_seconds = get_settings().sim_step_seconds
    try:
        orders = list(
            db.scalars(
                select(Order)
                .where(Order.user_id == user_id)
                .order_by(Order.created_at.desc(), Order.id.desc())
                .with_for_update()
            ).all()
        )
        changed = False
        for order in orders:
            if _advance_order_status(db, order, now, step_seconds):
                changed = True
        if changed:
            db.flush()
        results = [_build_order_result(db, order, now) for order in orders]
        if changed:
            db.commit()
        return results
    except Exception:
        db.rollback()
        raise


def track_order(
    db: Session,
    user_id: uuid.UUID,
    order_id: uuid.UUID | None = None,
) -> OrderResult:
    """Return an order (or the latest if order_id is None), persisting missed transitions."""
    now = datetime.now(timezone.utc)
    step_seconds = get_settings().sim_step_seconds
    try:
        stmt = select(Order).where(Order.user_id == user_id)
        if order_id is not None:
            stmt = stmt.where(Order.id == order_id)
        else:
            stmt = stmt.order_by(Order.created_at.desc(), Order.id.desc()).limit(1)

        order = db.scalar(stmt.with_for_update())
        if order is None:
            raise AppError(
                status_code=404,
                code="order_not_found",
                message="Order not found",
            )

        changed = _advance_order_status(db, order, now, step_seconds)
        if changed:
            db.flush()
        result = _build_order_result(db, order, now)
        if changed:
            db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def cancel_order(
    db: Session,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    reason: str | None = None,
) -> OrderResult:
    """Cancel an order while PLACED or ACCEPTED; idempotent if already CANCELLED."""
    del reason  # Accepted by API contract; no reason column exists on order_status_history.
    now = datetime.now(timezone.utc)
    step_seconds = get_settings().sim_step_seconds
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.user_id == user_id)
            .with_for_update()
        )
        if order is None:
            raise AppError(
                status_code=404,
                code="order_not_found",
                message="Order not found",
            )

        changed = _advance_order_status(db, order, now, step_seconds)
        if order.status == "CANCELLED":
            if changed:
                db.flush()
            result = _build_order_result(db, order, now)
            if changed:
                db.commit()
            return result

        if order.status not in CANCELLABLE_STATUSES:
            if changed:
                db.commit()
            raise AppError(
                status_code=409,
                code="NOT_CANCELLABLE",
                message=f"Order cannot be cancelled while {order.status}",
            )

        prev_status = order.status
        order.status = "CANCELLED"
        order.next_transition_at = None
        db.add(
            OrderStatusHistory(
                id=uuid.uuid4(),
                order_id=order.id,
                from_status=prev_status,
                to_status="CANCELLED",
                at=now,
                actor="user",
            )
        )
        db.flush()
        result = _build_order_result(db, order, now)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
