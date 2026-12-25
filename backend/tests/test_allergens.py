"""Unit tests for canonical allergen normalization and alias mapping."""
from __future__ import annotations

import pytest

from app.allergens import ALLERGEN_ALIASES, CANONICAL_ALLERGEN_SET, normalize_allergens


@pytest.mark.parametrize("raw", ["Tree Nut", "tree-nuts", "TREE NUT", "treenut", "treenuts"])
def test_tree_nut_variants(raw: str) -> None:
    assert normalize_allergens([raw]) == ["tree_nut"]


def test_nuts_expands_to_peanut_and_tree_nut() -> None:
    assert normalize_allergens(["nuts"]) == ["peanut", "tree_nut"]


def test_peanuts_and_peanut_deduplicate() -> None:
    assert normalize_allergens(["Peanuts", "peanut"]) == ["peanut"]


def test_soya_maps_to_soy() -> None:
    assert normalize_allergens(["soya"]) == ["soy"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("groundnut", ["peanut"]),
        ("groundnuts", ["peanut"]),
        ("milk", ["dairy"]),
        ("lactose", ["dairy"]),
        ("eggs", ["egg"]),
        ("soybean", ["soy"]),
        ("soybeans", ["soy"]),
        ("wheat", ["gluten"]),
        ("shellfishes", ["shellfish"]),
    ],
)
def test_remaining_aliases(raw: str, expected: list[str]) -> None:
    assert normalize_allergens([raw]) == expected


def test_all_alias_values_are_canonical_tuples() -> None:
    for targets in ALLERGEN_ALIASES.values():
        assert isinstance(targets, tuple)
        assert set(targets).issubset(CANONICAL_ALLERGEN_SET)


def test_unknown_allergen_raises() -> None:
    with pytest.raises(ValueError, match="sesame"):
        normalize_allergens(["sesame"])


@pytest.mark.parametrize("value", ["peanut", None, 123, {"soy"}])
def test_non_list_input_raises(value: object) -> None:
    with pytest.raises(ValueError, match="must be a list"):
        normalize_allergens(value)


@pytest.mark.parametrize("entry", [123, None, ["soy"]])
def test_non_string_entry_raises(entry: object) -> None:
    with pytest.raises(ValueError, match="must be a string"):
        normalize_allergens([entry])
