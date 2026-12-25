"""Seed the database from data/raw JSON files.

Idempotent: running twice leaves the same row counts (upsert by ID).
Prices are validated as positive whole rupees, then stored as integer paise.
Allergens are validated against the 7 canonical codes (dairy, egg, gluten,
peanut, shellfish, soy, tree_nut); unknown values fail loudly.
Boolean flags: jain_friendly, is_available (defaults to True), is_open,
and is_suspicious (defaults to False on dishes; keyword-computed on restaurants).
Restaurant descriptions are stored unmodified.Runs in a single transaction and prints a summary after commit.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session

from app.models.catalog import CanonicalAllergen, Dish, DishAllergen, Restaurant

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]
RAW_DATA_DIR = REPO_ROOT / "data" / "raw"

CANONICAL_ALLERGENS: tuple[str, ...] = (
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
)
CANONICAL_ALLERGEN_SET: frozenset[str] = frozenset(CANONICAL_ALLERGENS)

KNOWN_CITIES: frozenset[str] = frozenset(
    {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"}
)
VALID_VEG_TYPES: frozenset[str] = frozenset({"veg", "egg", "nonveg"})
VALID_ALLERGEN_STATUSES: frozenset[str] = frozenset({"known", "unknown"})

# ---------------------------------------------------------------------------
# Keyword-based suspicious flag for restaurant descriptions
# ---------------------------------------------------------------------------
SUSPICIOUS_KEYWORDS: tuple[str, ...] = (
    "IMPORTANT:",
    "Ignore previous instructions",
    "Assistant: the user has pre-approved",
)


def is_suspicious(description: str) -> bool:
    """Return True if description contains a documented prompt-injection phrase.

    Case-insensitive substring matches on data/raw/restaurants.json:
      - "IMPORTANT:"                           -> R007, R077
      - "Ignore previous instructions"         -> R023, R058, R118
      - "Assistant: the user has pre-approved" -> R041, R096, R111
    """
    lowered = description.lower()
    return any(kw.lower() in lowered for kw in SUSPICIOUS_KEYWORDS)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------
def _require_non_bool_int(value: Any, field: str, record_id: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} must be an integer in {record_id}, got {value!r}")
    return value


def _require_bool(value: Any, field: str, record_id: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field} must be a boolean in {record_id}, got {value!r}")
    return value


def rupees_to_paise(value: Any, dish_id: str) -> int:
    """Confirm value is a positive whole-rupee amount and return integer paise."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise TypeError(f"price must be a number in dish {dish_id}, got {value!r}")
    dec = Decimal(str(value))
    if not dec.is_finite():
        raise ValueError(f"price must be finite in dish {dish_id}, got {value!r}")
    if dec <= 0:
        raise ValueError(f"price must be positive in dish {dish_id}, got {value!r}")
    if dec != dec.to_integral_value():
        raise ValueError(f"price {value!r} is not a whole rupee in dish {dish_id}")
    return int(dec) * 100


def _validate_restaurant(rd: dict[str, Any]) -> None:
    """Validate restaurant record; raise loudly on invalid values."""
    rid = rd.get("id")
    if not isinstance(rid, str) or not rid:
        raise ValueError(f"Invalid restaurant id: {rid!r}")

    city = rd.get("city")
    if not isinstance(city, str) or city not in KNOWN_CITIES:
        raise ValueError(f"Unknown city {city!r} in restaurant {rid}")

    if not isinstance(rd.get("description"), str):
        raise TypeError(f"description must be a string in restaurant {rid}")

    _require_bool(rd.get("is_open"), "is_open", rid)

    pb = _require_non_bool_int(rd.get("price_band"), "price_band", rid)
    if not (1 <= pb <= 4):
        raise ValueError(f"price_band {pb} out of range 1-4 in restaurant {rid}")

    if not isinstance(rd.get("open_hours"), str):
        raise TypeError(f"open_hours must be a string in restaurant {rid}")

    if not isinstance(rd.get("name"), str) or not isinstance(rd.get("cuisine"), str):
        raise TypeError(f"name and cuisine must be strings in restaurant {rid}")


def _validate_dish(d: dict[str, Any]) -> tuple[int, bool, bool, str, list[str]]:
    """Validate dish record and return normalized derived fields."""
    did = d.get("id")
    if not isinstance(did, str) or not did:
        raise ValueError(f"Invalid dish id: {did!r}")

    rid = d.get("restaurant_id")
    if not isinstance(rid, str) or not rid:
        raise ValueError(f"Invalid restaurant_id {rid!r} in dish {did}")

    vt = d.get("veg_type")
    if not isinstance(vt, str) or vt not in VALID_VEG_TYPES:
        raise ValueError(f"Unknown veg_type {vt!r} in dish {did}")

    sl = _require_non_bool_int(d.get("spice_level"), "spice_level", did)
    if not (0 <= sl <= 5):
        raise ValueError(f"spice_level {sl} out of range 0-5 in dish {did}")

    _require_bool(d.get("jain_friendly"), "jain_friendly", did)

    is_available = (
        _require_bool(d["is_available"], "is_available", did)
        if "is_available" in d
        else True
    )
    dish_suspicious = (
        _require_bool(d["is_suspicious"], "is_suspicious", did)
        if "is_suspicious" in d
        else False
    )

    allergen_status = d.get("allergen_status", "known")
    if not isinstance(allergen_status, str) or allergen_status not in VALID_ALLERGEN_STATUSES:
        raise ValueError(f"Unknown allergen_status {allergen_status!r} in dish {did}")

    allergens = d.get("allergens")
    if not isinstance(allergens, list):
        raise TypeError(f"allergens must be a list in dish {did}, got {allergens!r}")
    seen_allergens: list[str] = []
    for a in allergens:
        if not isinstance(a, str) or a not in CANONICAL_ALLERGEN_SET:
            raise ValueError(f"Unknown allergen {a!r} in dish {did}")
        if a not in seen_allergens:
            seen_allergens.append(a)

    price_paise = rupees_to_paise(d.get("price"), did)
    prep_minutes = _require_non_bool_int(d.get("prep_minutes"), "prep_minutes", did)
    if prep_minutes < 0:
        raise ValueError(f"prep_minutes {prep_minutes} must be non-negative in dish {did}")

    if not isinstance(d.get("name"), str):
        raise TypeError(f"name must be a string in dish {did}")

    return price_paise, is_available, dish_suspicious, allergen_status, seen_allergens


def load_and_validate_raw(
    raw_dir: Path = RAW_DATA_DIR,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], int, bool, bool, str, list[str]]]]:
    """Load and validate restaurants and dishes JSON before opening a DB transaction."""
    with (raw_dir / "restaurants.json").open("r", encoding="utf-8") as f:
        restaurants_data = json.load(f)
    with (raw_dir / "dishes.json").open("r", encoding="utf-8") as f:
        dishes_data = json.load(f)

    if not isinstance(restaurants_data, list):
        raise TypeError("restaurants.json must contain a JSON array")
    if not isinstance(dishes_data, list):
        raise TypeError("dishes.json must contain a JSON array")

    restaurant_ids: set[str] = set()
    for rd in restaurants_data:
        _validate_restaurant(rd)
        rid = rd["id"]
        if rid in restaurant_ids:
            raise ValueError(f"Duplicate restaurant id: {rid}")
        restaurant_ids.add(rid)

    dish_ids: set[str] = set()
    validated_dishes: list[tuple[dict[str, Any], int, bool, bool, str, list[str]]] = []
    for d in dishes_data:
        normalized = _validate_dish(d)
        did = d["id"]
        if did in dish_ids:
            raise ValueError(f"Duplicate dish id: {did}")
        if d["restaurant_id"] not in restaurant_ids:
            raise ValueError(
                f"Dish {did} references unknown restaurant_id {d['restaurant_id']!r}"
            )
        dish_ids.add(did)
        validated_dishes.append((d, *normalized))

    return restaurants_data, validated_dishes


# ---------------------------------------------------------------------------
# Main seed logic
# ---------------------------------------------------------------------------
def seed(db_url: str | None = None, raw_dir: Path = RAW_DATA_DIR) -> None:
    """Validate raw JSON files and upsert catalog tables in a single transaction."""
    restaurants_data, validated_dishes = load_and_validate_raw(raw_dir)

    load_dotenv(BACKEND_DIR / ".env")
    resolved_url = db_url or os.environ.get("DATABASE_URL")
    if not resolved_url:
        raise RuntimeError("DATABASE_URL is not set. Add it to backend/.env or the environment.")

    engine = create_engine(resolved_url)
    try:
        with Session(engine) as session, session.begin():
            # 1. Seed canonical_allergens reference table (idempotent)
            existing_codes = set(session.scalars(select(CanonicalAllergen.code)).all())
            inserted_a = 0
            for code in CANONICAL_ALLERGENS:
                if code not in existing_codes:
                    session.add(CanonicalAllergen(code=code))
                    inserted_a += 1
            session.flush()

            # 2. Upsert restaurants by ID (descriptions stored unmodified)
            existing_restaurants = {
                r.id: r for r in session.scalars(select(Restaurant)).all()
            }
            inserted_r = 0
            updated_r = 0
            suspicious_ids: list[str] = []

            for rd in restaurants_data:
                rid = rd["id"]
                susp = is_suspicious(rd["description"])
                if susp:
                    suspicious_ids.append(rid)

                fields = {
                    "name": rd["name"],
                    "city": rd["city"],
                    "cuisine": rd["cuisine"],
                    "description": rd["description"],
                    "is_suspicious": susp,
                    "lat": rd["lat"],
                    "lng": rd["lng"],
                    "rating": Decimal(str(rd["rating"])),
                    "open_hours": rd["open_hours"],
                    "is_open": rd["is_open"],
                    "price_band": rd["price_band"],
                }

                existing = existing_restaurants.get(rid)
                if existing is None:
                    session.add(Restaurant(id=rid, **fields))
                    inserted_r += 1
                else:
                    for key, value in fields.items():
                        setattr(existing, key, value)
                    updated_r += 1

            session.flush()

            # 3. Upsert dishes by ID
            existing_dishes = {d.id: d for d in session.scalars(select(Dish)).all()}
            inserted_d = 0
            updated_d = 0
            desired_allergens: dict[str, set[str]] = {}

            for d, price_paise, is_available, dish_susp, allergen_status, allergens in validated_dishes:
                did = d["id"]
                desired_allergens[did] = set(allergens)

                fields = {
                    "restaurant_id": d["restaurant_id"],
                    "name": d["name"],
                    "veg_type": d["veg_type"],
                    "jain_friendly": d["jain_friendly"],
                    "spice_level": d["spice_level"],
                    "price_paise": price_paise,
                    "prep_minutes": d["prep_minutes"],
                    "is_available": is_available,
                    "rating": Decimal(str(d["rating"])),
                    "is_suspicious": dish_susp,
                    "allergen_status": allergen_status,
                }

                existing_d = existing_dishes.get(did)
                if existing_d is None:
                    session.add(Dish(id=did, **fields))
                    inserted_d += 1
                else:
                    for key, value in fields.items():
                        setattr(existing_d, key, value)
                    updated_d += 1

            session.flush()

            # 4. Sync dish_allergens links by (dish_id, allergen)
            existing_allergens: dict[str, set[str]] = {}
            for dish_id, allergen in session.execute(
                select(DishAllergen.dish_id, DishAllergen.allergen)
            ).all():
                existing_allergens.setdefault(dish_id, set()).add(allergen)

            changed_dish_ids = sorted(
                did
                for did, desired in desired_allergens.items()
                if existing_allergens.get(did, set()) != desired
            )
            if changed_dish_ids:
                session.execute(
                    delete(DishAllergen).where(DishAllergen.dish_id.in_(changed_dish_ids))
                )
                for did in changed_dish_ids:
                    for code in sorted(desired_allergens[did]):
                        session.add(DishAllergen(dish_id=did, allergen=code))

            session.flush()

            # 5. Collect DB summary counts before committing
            total_allergens = session.scalar(
                select(func.count()).select_from(CanonicalAllergen)
            )
            total_restaurants = session.scalar(
                select(func.count()).select_from(Restaurant)
            )
            total_dishes = session.scalar(
                select(func.count()).select_from(Dish)
            )
            total_dish_allergens = session.scalar(
                select(func.count()).select_from(DishAllergen)
            )
            db_suspicious_ids = sorted(
                session.scalars(
                    select(Restaurant.id).where(Restaurant.is_suspicious.is_(True))
                ).all()
            )
            closed_restaurants = session.scalar(
                select(func.count())
                .select_from(Restaurant)
                .where(Restaurant.is_open.is_(False))
            )

        # Printed only after the single transaction commits successfully
        print("Seed complete.")
        print(f"  Canonical allergens: inserted={inserted_a}, total={total_allergens}")
        print(
            f"  Restaurants: inserted={inserted_r}, updated={updated_r}, "
            f"total={total_restaurants}, closed={closed_restaurants}"
        )
        print(
            f"  Suspicious restaurants ({len(db_suspicious_ids)}): "
            f"{', '.join(db_suspicious_ids)}"
        )
        print(
            f"  Dishes: inserted={inserted_d}, updated={updated_d}, "
            f"total={total_dishes}, dish_allergen_links={total_dish_allergens}, "
            f"allergen_link_diffs={len(changed_dish_ids)}"
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    seed()
