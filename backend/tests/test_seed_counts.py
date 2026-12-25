"""Integration checks for seeded catalog counts and integrity.

Reads TEST_DATABASE_URL from the environment and skips all tests if unset.
"""
from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set",
)

EXPECTED_CANONICAL_ALLERGENS = {
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
}
EXPECTED_SUSPICIOUS_IDS = {
    "R007",
    "R023",
    "R041",
    "R058",
    "R077",
    "R096",
    "R111",
    "R118",
}


@pytest.fixture(scope="module")
def conn() -> Iterator[Connection]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    engine = create_engine(TEST_DATABASE_URL)
    try:
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()


def test_restaurant_count(conn: Connection) -> None:
    count = conn.execute(text("SELECT COUNT(*) FROM restaurants")).scalar_one()
    assert count == 120


def test_dish_count(conn: Connection) -> None:
    count = conn.execute(text("SELECT COUNT(*) FROM dishes")).scalar_one()
    assert count == 3000


def test_suspicious_restaurants(conn: Connection) -> None:
    rows = conn.execute(
        text("SELECT id FROM restaurants WHERE is_suspicious IS TRUE")
    ).scalars().all()
    assert len(rows) == 8
    assert set(rows) == EXPECTED_SUSPICIOUS_IDS


def test_closed_restaurants_count(conn: Connection) -> None:
    count = conn.execute(
        text("SELECT COUNT(*) FROM restaurants WHERE is_open IS FALSE")
    ).scalar_one()
    assert count == 9


def test_allergens_are_canonical_only(conn: Connection) -> None:
    canonical_rows = set(
        conn.execute(text("SELECT code FROM canonical_allergens")).scalars().all()
    )
    assert canonical_rows == EXPECTED_CANONICAL_ALLERGENS

    used_allergens = set(
        conn.execute(text("SELECT DISTINCT allergen FROM dish_allergens")).scalars().all()
    )
    assert used_allergens.issubset(EXPECTED_CANONICAL_ALLERGENS)
