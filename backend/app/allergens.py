"""Canonical allergen codes and shared alias normalization."""
from __future__ import annotations

from typing import Literal

AllergenCode = Literal[
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
]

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

# Common input spellings mapped to canonical codes.
ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "nuts": ("peanut", "tree_nut"),
    "tree_nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "eggs": ("egg",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "wheat": ("gluten",),
    "shellfishes": ("shellfish",),
}


def normalize_allergens(value: object) -> list[str]:
    """Map canonical codes and supported aliases to a sorted, unique canonical list.

    Raises ValueError on non-list input, non-string entries, or unknown names.
    """
    if not isinstance(value, list):
        raise ValueError("allergens must be a list")

    canonical: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("each allergen must be a string")
        key = item.strip().lower().replace("-", "_").replace(" ", "_")
        if key in CANONICAL_ALLERGEN_SET:
            canonical.add(key)
        elif key in ALLERGEN_ALIASES:
            canonical.update(ALLERGEN_ALIASES[key])
        else:
            raise ValueError(f"Unknown allergen: {item!r}")

    return sorted(canonical)
