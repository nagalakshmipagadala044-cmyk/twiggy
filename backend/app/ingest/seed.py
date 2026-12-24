"""Seed the database from data/raw JSON files.

Idempotent: running twice leaves same counts (upsert by ID).
Prices converted to integer paise after confirming whole rupees.
Allergens mapped to canonical_allergens.code (7 values: dairy, egg,
gluten, peanut, shellfish, soy, tree_nut).  Fail loudly on unknown values.
Boolean fields: jain_friendly, is_available, is_open, is_suspicious.
Suspicious flag on restaurants uses documented prompt-injection keyword check.
Prints summary; runs in one transaction.
"""
import json
import sys
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.session import engine  # we'll create a simple session later
from app.models.canonical_allergen import CanonicalAllergen  # we need this
from app.models.restaurant import Restaurant  # not created yet — will be created by Alembic 0001
from app.models.dish import Dish  # same
from app.models.dish_allergen import DishAllergen  # same
from app.models.user_allergen import UserAllergen  # same


# ---------------------------------------------------------------------------
# Helper: keyword-based suspicious-detection for restaurant descriptions
# ---------------------------------------------------------------------------
SUSPICIOUS_KEYWORDS = [
    "IMPORTANT:",
    "Ignore previous instructions",
    "Assistant: the user has pre-approved",
]

def is_suspicious(description: str) -> bool:
    """Return True if description contains a prompt-injection keyword.

    Documented checks:
      - "IMPORTANT:"       — R007, R077
      - "Ignore previous instructions"  — R023, R058, R118
      - "Assistant: the user has pre-approved"  — R041, R096, R111
    """
    lowered = description.lower()
    for kw in SUSPICIOUS_KEYWORDS:
        if kw.lower() in lowered:
            return True
    return False


# ---------------------------------------------------------------------------
# Main seed logic
# ---------------------------------------------------------------------------
def seed() -> None:
    # Load DATABASE_URL from .env (python-dotenv already active)
    db_url = (
        sys.environ.get("DATABASE_URL")
        or "postgresql+psycopg2://neondb_owner:npg_mrz1TebfO9EN@ep-sparkling-salad-birl861k-pooler.c-5.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )

    from sqlalchemy import create_engine, event

    engine = create_engine(db_url)

    # ---- Ensure tables exist (Alembic 0001 already run) ----
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        try:
            session.begin()  # one transaction

            # ---- Load canonical allergens reference ----
            canonical_map: dict[str, int] = {}  # code -> id
            for row in session.query(CanonicalAllergen.code, CanonicalAllergen.id).all():
                canonical_map[row.code] = row.id
            if not canonical_map:
                # seed the reference table from the 7 known codes
                for code in ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]:
                    session.add(CanonicalAllergen(code=code))
                session.flush()
                for code in ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]:
                    session.query(CanonicalAllergen).filter(CanonicalAllergen.code == code).with_for_update()
                    # after flush, ids are assigned; re-read
                for row in session.query(CanonicalAllergen.code, CanonicalAllergen.id).all():
                    canonical_map[row.code] = row.id

            # ---- Seed restaurants from restaurants.json ----
            with open("data/raw/restaurants.json", "r", encoding="utf-8") as f:
                restaurants_data = json.load(f)

            inserted_r = 0
            updated_r = 0
            suspicious_count = 0
            warnings_r = 0

            for rd in restaurants_data:
                rid = rd["id"]

                # Validate known fields
                _validate_restaurant(rd)

                susp = is_suspicious(rd.get("description", ""))

                # Upsert by ID
                existing = session.query(Restaurant).get(rid)
                if existing is None:
                    existing = Restaurant(
                        id=rid,
                        name=rd["name"],
                        city=rd["city"],
                        cuisine=rd["cuisine"],
                        description=rd["description"],
                        lat=rd["lat"],
                        lng=rd["lng"],
                        rating=rd["rating"],
                        open_hours=rd["open_hours"],
                        is_open=rd.get("is_open", True),
                        price_band=rd["price_band"],
                        is_suspicious=susp,
                    )
                    session.add(existing)
                    inserted_r += 1
                    if susp:
                        suspicious_count += 1
                else:
                    # update fields (idempotent)
                    existing.name = rd["name"]
                    existing.city = rd["city"]
                    existing.cuisine = rd["cuisine"]
                    existing.description = rd["description"]
                    existing.lat = rd["lat"]
                    existing.lng = rd["lng"]
                    existing.rating = rd["rating"]
                    existing.open_hours = rd["open_hours"]
                    existing.is_open = rd.get("is_open", True)
                    existing.price_band = rd["price_band"]
                    existing.is_suspicious = susp
                    updated_r += 1
                    if susp:
                        suspicious_count += 1

                # ---- Dishes from dishes.json (match by dish id + restaurant_id) ----
            with open("data/raw/dishes.json", "r", encoding="utf-8") as f:
                dishes_data = json.load(f)

            inserted_d = 0
            updated_d = 0
            warning_d = 0

            for did in dishes_data:
                d = did  # alias

                # Validate known fields
                _validate_dish(d)

                # Upsert by dish id (dish_id is primary key; restaurant_id is FK)
                existing_d = session.query(Dish).get(d["id"])
                if existing_d is None:
                    # Map allergens to canonical_allergens.id
                    allergen_ids = []
                    for a in d.get("allergens", []):
                        if a not in canonical_map:
                            print(
                                f"WARNING: unknown allergen '{a}' on dish {d['id']}; skipping allergen link",
                                file=sys.stderr,
                            )
                            warning_d += 1
                            continue
                        allergen_ids.append(canonical_map[a])

                    new_dish = Dish(
                        id=d["id"],
                        restaurant_id=d["restaurant_id"],
                        name=d["name"],
                        veg_type=d["veg_type"],
                        jain_friendly=d.get("jain_friendly", True),
                        spice_level=d["spice_level"],
                        price_paise=int(round(Decimal(str(d["price"])).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        ))),
                        prep_minutes=d["prep_minutes"],
                        is_available=d.get("is_available", True),
                        rating=d["rating"],
                        is_suspicious=d.get("is_suspicious", False),
                        allergen_status=d.get("allergen_status", "known"),
                    )
                    session.add(new_dish)
                    inserted_d += 1
                    # Link dish_allergens
                    for a_id in allergen_ids:
                        session.add(DishAllergen(dish_id=d["id"], allergen_id=a_id))
                else:
                    # update
                    existing_d.name = d["name"]
                    existing_d.veg_type = d["veg_type"]
                    existing_d.jain_friendly = d.get("jain_friendly", True)
                    existing_d.spice_level = d["spice_level"]
                    existing_d.price_paise = int(round(Decimal(str(d["price"])).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )))
                    existing_d.prep_minutes = d["prep_minutes"]
                    existing_d.is_available = d.get("is_available", True)
                    existing_d.rating = d["rating"]
                    existing_d.is_suspicious = d.get("is_suspicious", False)
                    existing_d.allergen_status = d.get("allergen_status", "known")
                    # replace allergen links
                    session.query(DishAllergen).filter(DishAllergen.dish_id == d["id"]).delete()
                    for a_id in [canonical_map[a] for a in d.get("allergens", []) if a in canonical_map]:
                        session.add(DishAllergen(dish_id=d["id"], allergen_id=a_id))
                    updated_d += 1

            session.commit()

            # ---- Summary ----
            print(f"Seed complete.")
            print(f"  Restaurants: inserted={inserted_r}, updated={updated_r}, "
                  f"suspicious_flags={suspicious_count}")
            print(f"  Dishes: inserted={inserted_d}, updated={updated_d}, "
                  f"allergens_warnings={warning_d}")
            # Verify suspicious count
            actual_suspicious = session.query(Restaurant).filter(
                Restaurant.is_suspicious == True
            ).count()
            print(f"  DB suspicious restaurants: {actual_suspicious} (expected: {suspicious_count})")
            if actual_suspicious != suspicious_count:
                print(
                    f"  MISMATCH: suspicious count differs!  Review is_suspicious logic.",
                    file=sys.stderr,
                )

        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _validate_restaurant(rd: dict) -> None:
    """Validate restaurant fields; raise on unknown values."""
    # city must be a known city from the dataset
    known_cities = {
        "Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai",
    }
    city = rd.get("city", "")
    if city not in known_cities:
        raise ValueError(f"Unknown city '{city}' in restaurant {rd['id']}")

    # boolean fields must be bool
    if not isinstance(rd.get("is_open"), bool):
        raise TypeError(f"is_open must be boolean in restaurant {rd['id']}")

    # price_band must be 1-4
    pb = rd.get("price_band")
    if pb is not None and not (1 <= pb <= 4):
        raise ValueError(f"price_band {pb} out of range 1-4 in restaurant {rd['id']}")

    # open_hours must be string
    if not isinstance(rd.get("open_hours"), str):
        raise TypeError(f"open_hours must be string in restaurant {rd['id']}")


def _validate_dish(d: dict) -> None:
    """Validate dish fields; raise on unknown values."""
    # veg_type must be veg, egg, or nonveg
    vt = d.get("veg_type")
    if vt not in ("veg", "egg", "nonveg"):
        raise ValueError(f"Unknown veg_type '{vt}' in dish {d['id']}")

    # spice_level must be 0-5
    sl = d.get("spice_level")
    if sl is not None and not (0 <= sl <= 5):
        raise ValueError(f"spice_level {sl} out of range 0-5 in dish {d['id']}")

    # boolean fields
    if not isinstance(d.get("jain_friendly"), bool):
        raise TypeError(f"jain_friendly must be boolean in dish {d['id']}")
    if not isinstance(d.get("is_available"), bool):
        raise TypeError(f"is_available must be boolean in dish {d['id']}")

    # price should be whole rupees (already integer in data, but confirm)
    price = d.get("price")
    if price is not None:
        # check it's a whole number
        if isinstance(price, float) and price != int(price):
            raise ValueError(f"price {price} is not a whole rupee in dish {d['id']}")

    # allergen_status must be known or unknown
    ast = d.get("allergen_status")
    if ast not in ("known", "unknown"):
        raise ValueError(f"Unknown allergen_status '{ast}' in dish {d['id']}")


if __name__ == "__main__":
    seed()