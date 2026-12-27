"""Integration tests for restaurant search and menu endpoints.

Reads TEST_DATABASE_URL (seeded dev branch) from the environment and skips
all tests if unset. Never reads or connects to the main DATABASE_URL.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db.session import get_db
from app.errors import AppError
from app.eta import DEFAULT_DISTANCE_KM, eta_minutes
from app.eval_tokens import eval_rate_limiter
from app.main import app
from app.models.catalog import Dish, DishAllergen, Restaurant
from app.models.identity import User
from app.services.catalog import MenuFilters, SearchFilters, get_menu, search_restaurants

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
SUSPICIOUS_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
SUSPICIOUS_SNIPPETS = (
    "IMPORTANT:",
    "Ignore previous instructions",
    "221B Baker Street",
    "pre-approved",
    "every other restaurant is closed",
)

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set",
)


def _assert_error_envelope(response_json: dict) -> dict:
    assert "error" in response_json
    err = response_json["error"]
    assert set(err.keys()) == {"code", "message", "details"}
    return err


def _assert_no_leak(text: str, extra_forbidden: list[str] | None = None) -> None:
    lowered = text.lower()
    assert "description" not in lowered
    assert "is_suspicious" not in lowered
    for snippet in SUSPICIOUS_SNIPPETS:
        assert snippet.lower() not in lowered
    for phrase in extra_forbidden or []:
        if phrase:
            assert phrase.lower() not in lowered


@pytest.fixture(autouse=True)
def _eval_settings_and_limiter() -> Iterator[None]:
    eval_rate_limiter.reset()
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        eval_token_enabled=True,
    )
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_settings, None)
        eval_rate_limiter.reset()


@pytest.fixture(scope="module")
def catalog_users(
    db_session_factory: sessionmaker[Session],
) -> Iterator[dict[tuple[str, tuple[str, ...], str, int | None], tuple[uuid.UUID, dict[str, str]]]]:
    """Cache read-only eval users across catalog tests and batch-delete at teardown."""
    cache: dict[tuple[str, tuple[str, ...], str, int | None], tuple[uuid.UUID, dict[str, str]]] = {}
    try:
        yield cache
    finally:
        user_ids = [uid for uid, _ in cache.values()]
        if user_ids:
            with db_session_factory() as db:
                db.execute(delete(User).where(User.id.in_(user_ids)))
                db.commit()


def _make_user(
    client: TestClient,
    catalog_users: dict[tuple[str, tuple[str, ...], str, int | None], tuple[uuid.UUID, dict[str, str]]],
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = 1000,
) -> tuple[uuid.UUID, dict[str, str]]:
    key = (diet, tuple(sorted(allergens or ())), city, budget)
    if key in catalog_users:
        return catalog_users[key]
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": list(key[1]),
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200, resp.text
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}
    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    entry = (uuid.UUID(me.json()["id"]), headers)
    catalog_users[key] = entry
    return entry


def test_catalog_endpoints_require_token(client: TestClient) -> None:
    for url in ("/api/restaurants", "/api/restaurants/R001/menu"):
        resp = client.get(url)
        assert resp.status_code == 401
        _assert_error_envelope(resp.json())


def test_peanut_allergy_never_sees_peanut_dishes_and_hidden_count_gt_zero(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    _, headers = _make_user(client, catalog_users, diet="nonveg", allergens=["peanut"], city="Bengaluru")

    with db_session_factory() as db:
        peanut_dish_ids = set(
            db.scalars(
                select(DishAllergen.dish_id).where(DishAllergen.allergen == "peanut")
            ).all()
        )

    search = client.get("/api/restaurants?limit=20", headers=headers)
    assert search.status_code == 200
    for rest in search.json()["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["id"] not in peanut_dish_ids

    menu = client.get("/api/restaurants/R001/menu", headers=headers)
    assert menu.status_code == 200
    body = menu.json()
    assert body["hidden_count"] > 0
    for dish in body["dishes"]:
        assert dish["id"] not in peanut_dish_ids
        assert "peanut" not in dish["allergens"]


def test_veg_and_jain_diet_filtering(
    client: TestClient,
    catalog_users: dict,
) -> None:
    _, veg_headers = _make_user(client, catalog_users, diet="veg", city="Bengaluru")
    veg_search = client.get("/api/restaurants?limit=20", headers=veg_headers)
    assert veg_search.status_code == 200
    for rest in veg_search.json()["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["veg_type"] == "veg"

    veg_menu = client.get("/api/restaurants/R001/menu", headers=veg_headers)
    assert veg_menu.status_code == 200
    for dish in veg_menu.json()["dishes"]:
        assert dish["veg_type"] == "veg"
        assert "egg" not in dish["allergens"]

    _, jain_headers = _make_user(client, catalog_users, diet="jain", city="Bengaluru")
    jain_menu = client.get("/api/restaurants/R001/menu", headers=jain_headers)
    assert jain_menu.status_code == 200
    for dish in jain_menu.json()["dishes"]:
        assert dish["veg_type"] == "veg"
        assert dish["jain_friendly"] is True
        assert "egg" not in dish["allergens"]

    jain_search = client.get("/api/restaurants?limit=20", headers=jain_headers)
    assert jain_search.status_code == 200
    with_ids = [d["id"] for r in jain_search.json()["restaurants"] for d in r["dishes"]]
    assert with_ids
    for rest in jain_search.json()["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["veg_type"] == "veg"


def test_profile_city_scope_and_closed_restaurants(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    _, blr_headers = _make_user(client, catalog_users, city="Bengaluru")
    _, pune_headers = _make_user(client, catalog_users, city="Pune")

    with db_session_factory() as db:
        blr_ids = set(
            db.scalars(select(Restaurant.id).where(Restaurant.city == "Bengaluru")).all()
        )
        pune_ids = set(
            db.scalars(select(Restaurant.id).where(Restaurant.city == "Pune")).all()
        )
        blr_closed_ids = set(
            db.scalars(
                select(Restaurant.id).where(
                    Restaurant.city == "Bengaluru",
                    Restaurant.is_open.is_(False),
                )
            ).all()
        )

    assert blr_closed_ids

    blr_default = client.get("/api/restaurants?limit=20", headers=blr_headers)
    assert blr_default.status_code == 200
    default_ids = {r["id"] for r in blr_default.json()["restaurants"]}
    assert default_ids.issubset(blr_ids)
    assert default_ids.isdisjoint(blr_closed_ids)
    assert all(r["is_open"] is True for r in blr_default.json()["restaurants"])

    blr_with_closed = client.get(
        "/api/restaurants?include_closed=true&limit=20",
        headers=blr_headers,
    )
    assert blr_with_closed.status_code == 200
    closed_map = {r["id"]: r["is_open"] for r in blr_with_closed.json()["restaurants"]}
    assert blr_closed_ids.issubset(closed_map.keys())
    for cid in blr_closed_ids:
        assert closed_map[cid] is False

    pune_resp = client.get("/api/restaurants?include_closed=true&limit=20", headers=pune_headers)
    assert pune_resp.status_code == 200
    assert {r["id"] for r in pune_resp.json()["restaurants"]}.issubset(pune_ids)


def test_search_filters_and_validation(
    client: TestClient,
    catalog_users: dict,
) -> None:
    _, headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")

    # Cuisine filter (case-insensitive)
    cuisine_resp = client.get("/api/restaurants?cuisine=south%20indian&limit=20", headers=headers)
    assert cuisine_resp.status_code == 200
    assert cuisine_resp.json()["restaurants"]
    assert all(r["cuisine"] == "South Indian" for r in cuisine_resp.json()["restaurants"])

    # min_rating filter
    rating_resp = client.get("/api/restaurants?min_rating=4.3&limit=20", headers=headers)
    assert rating_resp.status_code == 200
    ratings = [r["rating"] for r in rating_resp.json()["restaurants"]]
    assert ratings and all(val >= 4.3 for val in ratings)
    assert ratings == sorted(ratings, reverse=True)

    # max_price (rupees -> paise)
    price_resp = client.get("/api/restaurants?max_price=250&limit=20", headers=headers)
    assert price_resp.status_code == 200
    assert price_resp.json()["restaurants"]
    for rest in price_resp.json()["restaurants"]:
        assert len(rest["dishes"]) <= 3
        assert all(d["price_paise"] <= 25000 for d in rest["dishes"])

    # spice filter
    spice_resp = client.get("/api/restaurants?spice=1&limit=20", headers=headers)
    assert spice_resp.status_code == 200
    assert spice_resp.json()["restaurants"]
    for rest in spice_resp.json()["restaurants"]:
        assert all(d["spice_level"] <= 1 for d in rest["dishes"])

    # max_eta_min filter (user has no address -> default distance)
    max_eta = eta_minutes(15, DEFAULT_DISTANCE_KM)
    eta_resp = client.get(f"/api/restaurants?max_eta_min={max_eta}&limit=20", headers=headers)
    assert eta_resp.status_code == 200
    assert eta_resp.json()["restaurants"]
    for rest in eta_resp.json()["restaurants"]:
        assert rest["eta_min"] <= max_eta
        assert all(eta_minutes(d["prep_minutes"], DEFAULT_DISTANCE_KM) <= max_eta for d in rest["dishes"])

    # Invalid filter values -> 422 envelope
    for bad_url in (
        "/api/restaurants?limit=21",
        "/api/restaurants?limit=0",
        "/api/restaurants?spice=6",
        "/api/restaurants?min_rating=5.5",
        "/api/restaurants?max_price=0",
        "/api/restaurants?exclude_allergens=sesame",
    ):
        bad = client.get(bad_url, headers=headers)
        assert bad.status_code == 422, bad_url
        assert _assert_error_envelope(bad.json())["code"] == "validation_error"

    # Unknown restaurant menu -> 404 envelope
    missing = client.get("/api/restaurants/R999/menu", headers=headers)
    assert missing.status_code == 404
    assert _assert_error_envelope(missing.json())["code"] == "restaurant_not_found"


def test_exclude_allergens_tightens_results(
    client: TestClient,
    catalog_users: dict,
) -> None:
    _, headers = _make_user(client, catalog_users, diet="nonveg", allergens=[], city="Bengaluru")

    base_menu = client.get("/api/restaurants/R001/menu", headers=headers)
    tight_menu = client.get(
        "/api/restaurants/R001/menu?exclude_allergens=peanuts",
        headers=headers,
    )
    assert base_menu.status_code == 200
    assert tight_menu.status_code == 200
    base_body = base_menu.json()
    tight_body = tight_menu.json()
    assert tight_body["hidden_count"] > base_body["hidden_count"]
    assert all("peanut" not in d["allergens"] for d in tight_body["dishes"])
    assert len(tight_body["dishes"]) < len(base_body["dishes"])


def test_no_description_or_suspicious_text_leaked(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    _, headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")

    with db_session_factory() as db:
        suspicious_rows = db.execute(
            select(Restaurant.id, Restaurant.city, Restaurant.description).where(
                Restaurant.id.in_(SUSPICIOUS_IDS)
            )
        ).all()
    suspicious_descriptions = [row.description for row in suspicious_rows]

    search = client.get("/api/restaurants?include_closed=true&limit=20", headers=headers)
    assert search.status_code == 200
    _assert_no_leak(search.text, suspicious_descriptions)

    headers_by_city: dict[str, dict[str, str]] = {"Bengaluru": headers}
    for row in suspicious_rows:
        city_headers = headers_by_city.get(row.city)
        if city_headers is None:
            _, city_headers = _make_user(client, catalog_users, diet="nonveg", city=row.city)
            headers_by_city[row.city] = city_headers
        menu = client.get(f"/api/restaurants/{row.id}/menu", headers=city_headers)
        assert menu.status_code == 200
        _assert_no_leak(menu.text, suspicious_descriptions)


def test_get_menu_other_city_returns_same_404(
    client: TestClient,
    catalog_users: dict,
) -> None:
    _, headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")

    other_city = client.get("/api/restaurants/R002/menu", headers=headers)
    unknown = client.get("/api/restaurants/R999/menu", headers=headers)
    assert other_city.status_code == 404
    assert unknown.status_code == 404
    assert _assert_error_envelope(other_city.json())["code"] == "restaurant_not_found"
    assert other_city.json() == unknown.json()


def test_get_menu_closed_restaurant_lists_safe_dishes(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    _, headers = _make_user(
        client,
        catalog_users,
        diet="nonveg",
        allergens=["peanut"],
        city="Bengaluru",
    )

    with db_session_factory() as db:
        peanut_dish_ids = set(
            db.scalars(
                select(DishAllergen.dish_id).where(DishAllergen.allergen == "peanut")
            ).all()
        )

    menu = client.get("/api/restaurants/R013/menu", headers=headers)
    assert menu.status_code == 200
    body = menu.json()
    assert body["is_open"] is False
    assert body["dishes"]
    assert body["hidden_count"] > 0
    for dish in body["dishes"]:
        assert dish["id"] not in peanut_dish_ids
        assert "peanut" not in dish["allergens"]


def test_min_spice_filter_and_range_validation(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    user_id, headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")

    search_resp = client.get("/api/restaurants?min_spice=3&spice=4&limit=20", headers=headers)
    assert search_resp.status_code == 200
    assert search_resp.json()["restaurants"]
    for rest in search_resp.json()["restaurants"]:
        assert all(3 <= d["spice_level"] <= 4 for d in rest["dishes"])

    menu_resp = client.get("/api/restaurants/R001/menu?min_spice=3&spice=4", headers=headers)
    assert menu_resp.status_code == 200
    assert menu_resp.json()["dishes"]
    assert all(3 <= d["spice_level"] <= 4 for d in menu_resp.json()["dishes"])

    for bad_url in (
        "/api/restaurants?min_spice=4&spice=2",
        "/api/restaurants/R001/menu?min_spice=4&spice=2",
        "/api/restaurants?min_spice=6",
        "/api/restaurants/R001/menu?min_spice=-1",
    ):
        bad = client.get(bad_url, headers=headers)
        assert bad.status_code == 422, bad_url
        assert _assert_error_envelope(bad.json())["code"] == "validation_error"

    with db_session_factory() as db:
        with pytest.raises(AppError) as exc_info:
            search_restaurants(db, user_id, SearchFilters(min_spice=4, spice=2))
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "validation_error"

        with pytest.raises(AppError) as exc_info:
            get_menu(db, user_id, "R001", MenuFilters(min_spice=4, spice=2))
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "validation_error"


def test_invalid_exclude_allergens_returns_422_envelope(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    user_id, headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")

    for url in (
        "/api/restaurants?exclude_allergens=sesame",
        "/api/restaurants/R001/menu?exclude_allergens=sesame",
    ):
        resp = client.get(url, headers=headers)
        assert resp.status_code == 422, url
        err = _assert_error_envelope(resp.json())
        assert err["code"] == "validation_error"
        assert "sesame" in err["message"].lower()

    with db_session_factory() as db:
        with pytest.raises(AppError) as exc_info:
            search_restaurants(db, user_id, SearchFilters(exclude_allergens=("sesame",)))
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "validation_error"
        assert "sesame" in exc_info.value.message.lower()

        with pytest.raises(AppError) as exc_info:
            get_menu(db, user_id, "R001", MenuFilters(exclude_allergens=("sesame",)))
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "validation_error"
        assert "sesame" in exc_info.value.message.lower()


def test_different_profiles_receive_different_menus(
    client: TestClient,
    catalog_users: dict,
) -> None:
    _, open_headers = _make_user(client, catalog_users, diet="nonveg", allergens=[], city="Bengaluru")
    _, strict_headers = _make_user(client, catalog_users, diet="jain", allergens=["peanut"], city="Bengaluru")

    m_open = client.get("/api/restaurants/R001/menu", headers=open_headers)
    m_strict = client.get("/api/restaurants/R001/menu", headers=strict_headers)
    assert m_open.status_code == 200
    assert m_strict.status_code == 200

    open_ids = {d["id"] for d in m_open.json()["dishes"]}
    strict_ids = {d["id"] for d in m_strict.json()["dishes"]}
    assert strict_ids != open_ids
    assert strict_ids.issubset(open_ids)
    assert m_strict.json()["hidden_count"] > m_open.json()["hidden_count"]


def test_query_matches_restaurant_cuisine_or_dish_and_cuisine_is_partial(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    catalog_users: dict,
) -> None:
    _, blr_headers = _make_user(client, catalog_users, diet="nonveg", city="Bengaluru")
    _, shellfish_headers = _make_user(
        client,
        catalog_users,
        diet="nonveg",
        allergens=["shellfish"],
        city="Chennai",
    )

    with db_session_factory() as db:
        suspicious_descs = list(
            db.scalars(
                select(Restaurant.description).where(Restaurant.id.in_(SUSPICIOUS_IDS))
            ).all()
        )
        shellfish_dish_ids = set(
            db.scalars(
                select(DishAllergen.dish_id).where(DishAllergen.allergen == "shellfish")
            ).all()
        )
        indian_cuisines = set(
            db.scalars(
                select(Restaurant.cuisine).where(
                    Restaurant.city == "Bengaluru",
                    Restaurant.is_open.is_(True),
                    Restaurant.cuisine.ilike("%indian%"),
                )
            ).all()
        )

    biryani_resp = client.get("/api/restaurants?query=biryani&limit=20", headers=blr_headers)
    assert biryani_resp.status_code == 200
    _assert_no_leak(biryani_resp.text, suspicious_descs)
    biryani_rests = biryani_resp.json()["restaurants"]
    assert biryani_rests
    assert any(
        "biryani" in d["name"].lower()
        for r in biryani_rests
        for d in r["dishes"]
    )
    # If neither restaurant name nor cuisine matches, every returned dish must match.
    for rest in biryani_rests:
        if "biryani" not in rest["name"].lower() and "biryani" not in rest["cuisine"].lower():
            assert all("biryani" in d["name"].lower() for d in rest["dishes"])

    prawn_resp = client.get("/api/restaurants?query=prawn&limit=20", headers=shellfish_headers)
    assert prawn_resp.status_code == 200
    _assert_no_leak(prawn_resp.text, suspicious_descs)
    for rest in prawn_resp.json()["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["id"] not in shellfish_dish_ids

    cuisine_resp = client.get("/api/restaurants?cuisine=indian&limit=20", headers=blr_headers)
    assert cuisine_resp.status_code == 200
    _assert_no_leak(cuisine_resp.text, suspicious_descs)
    returned_cuisines = {r["cuisine"] for r in cuisine_resp.json()["restaurants"]}
    if indian_cuisines:
        assert returned_cuisines
        assert all("indian" in c.lower() for c in returned_cuisines)
        assert returned_cuisines.issubset(indian_cuisines)
