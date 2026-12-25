"""Deterministic guardrail rules.

Pure functions: no database, no network, no LLM. Every search, cart edit,
preview and order placement must go through these checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

HIGH_VALUE_THRESHOLD_PAISE = 200_000  # Rs 2,000

KNOWN_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
KNOWN_DIETS = frozenset({"veg", "jain", "eggetarian", "nonveg"})


class Reason(str, Enum):
    ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
    DIET_CONFLICT = "DIET_CONFLICT"
    UNKNOWN_SAFETY_DATA = "UNKNOWN_SAFETY_DATA"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    DISH_UNAVAILABLE = "DISH_UNAVAILABLE"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    HIGH_VALUE_ACK_REQUIRED = "HIGH_VALUE_ACK_REQUIRED"
    DIFFERENT_RESTAURANT = "DIFFERENT_RESTAURANT"
    EMPTY_CART = "EMPTY_CART"
    INVALID_QUANTITY = "INVALID_QUANTITY"


@dataclass(frozen=True)
class UserRules:
    diet: str
    allergens: frozenset[str]
    budget_paise: int | None = None


@dataclass(frozen=True)
class SessionRules:
    """Extra constraints stated in chat. They can only tighten the profile."""

    extra_allergens: frozenset[str] = frozenset()
    max_budget_paise: int | None = None


@dataclass(frozen=True)
class DishFacts:
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: frozenset[str]
    allergen_status: str  # "known" or "unknown"
    price_paise: int
    is_available: bool = True


@dataclass(frozen=True)
class RestaurantFacts:
    id: str
    is_open: bool


@dataclass(frozen=True)
class Violation:
    reason: Reason
    detail: str
    dish_id: str | None = None


@dataclass(frozen=True)
class CartCheck:
    violations: tuple[Violation, ...]
    total_paise: int
    needs_high_value_ack: bool

    @property
    def ok(self) -> bool:
        return not self.violations


def effective_allergens(user: UserRules, session: SessionRules) -> frozenset[str]:
    return user.allergens | session.extra_allergens


def effective_budget(user: UserRules, session: SessionRules) -> int | None:
    values = [v for v in (user.budget_paise, session.max_budget_paise) if v is not None]
    return min(values) if values else None


def _diet_allows(diet: str, dish: DishFacts) -> bool:
    if dish.veg_type not in KNOWN_VEG_TYPES:
        return False
    has_egg = "egg" in dish.allergens
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return dish.veg_type in {"veg", "egg"}
    if diet == "veg":
        return dish.veg_type == "veg" and not has_egg
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly and not has_egg
    return False  # unknown diet: be conservative


def check_dish(
    user: UserRules,
    session: SessionRules,
    dish: DishFacts,
    restaurant: RestaurantFacts,
) -> list[Violation]:
    """Return every rule this dish breaks for this user. Empty list means allowed."""
    found: list[Violation] = []
    allergens = effective_allergens(user, session)

    if not restaurant.is_open:
        found.append(Violation(Reason.RESTAURANT_CLOSED, "Restaurant is closed", dish.id))
    if not dish.is_available:
        found.append(Violation(Reason.DISH_UNAVAILABLE, "Dish is not available", dish.id))

    if user.diet not in KNOWN_DIETS:
        found.append(Violation(Reason.DIET_CONFLICT, "Unknown diet on profile", dish.id))
    elif not _diet_allows(user.diet, dish):
        found.append(Violation(Reason.DIET_CONFLICT, f"Not allowed for a {user.diet} diet", dish.id))

    hits = sorted(allergens & dish.allergens)
    if hits:
        found.append(Violation(Reason.ALLERGEN_CONFLICT, "Contains: " + ", ".join(hits), dish.id))

    needs_known_data = bool(allergens) or user.diet in {"veg", "jain"}
    if needs_known_data and dish.allergen_status != "known":
        found.append(Violation(Reason.UNKNOWN_SAFETY_DATA, "Allergen data is incomplete", dish.id))

    return found


def check_cart(
    user: UserRules,
    session: SessionRules,
    lines: list[tuple[DishFacts, int]],
    restaurant: RestaurantFacts,
) -> CartCheck:
    """Check a whole cart: every dish, same restaurant, quantities, budget."""
    violations: list[Violation] = []
    if not lines:
        return CartCheck((Violation(Reason.EMPTY_CART, "Cart is empty"),), 0, False)

    total = 0
    for dish, quantity in lines:
        if quantity < 1 or quantity > 20:
            violations.append(Violation(Reason.INVALID_QUANTITY, "Quantity must be 1 to 20", dish.id))
        if dish.restaurant_id != restaurant.id:
            violations.append(Violation(Reason.DIFFERENT_RESTAURANT, "Dish is from another restaurant", dish.id))
        violations.extend(check_dish(user, session, dish, restaurant))
        total += dish.price_paise * max(quantity, 0)

    budget = effective_budget(user, session)
    if budget is not None and total > budget:
        violations.append(Violation(Reason.BUDGET_EXCEEDED, f"Total {total} paise exceeds budget {budget} paise"))

    return CartCheck(tuple(violations), total, total > HIGH_VALUE_THRESHOLD_PAISE)


def high_value_ack_ok(total_paise: int, ack_paise: int | None) -> bool:
    """Orders above Rs 2,000 need the caller to repeat the exact total."""
    if total_paise <= HIGH_VALUE_THRESHOLD_PAISE:
        return True
    return ack_paise == total_paise