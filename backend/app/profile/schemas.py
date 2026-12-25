"""Pydantic schemas for user profile and address endpoints."""
from __future__ import annotations

import math
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]
AllergenCode = Literal[
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
]
CityName = Literal[
    "Bengaluru",
    "Mumbai",
    "Delhi",
    "Hyderabad",
    "Pune",
    "Chennai",
]

# Keep budget_paise safely within signed 32-bit PostgreSQL INTEGER range.
MAX_BUDGET_RUPEES = 20_000_000


class ProfileUpsertRequest(BaseModel):
    diet: DietType
    allergens: list[AllergenCode] = Field(default_factory=list)
    city: CityName
    budget: int | None = Field(default=None, gt=0, le=MAX_BUDGET_RUPEES)

    @field_validator("budget", mode="before")
    @classmethod
    def _require_whole_rupees(cls, value: object) -> object:
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError("budget must be a whole number of rupees")
        return value

    @field_validator("allergens", mode="after")
    @classmethod
    def _deduplicate_allergens(cls, value: list[AllergenCode]) -> list[AllergenCode]:
        return sorted(set(value))


class ProfileResponse(BaseModel):
    diet: DietType
    allergens: list[AllergenCode]
    city: CityName
    budget: int | None


class AddressCreateRequest(BaseModel):
    city: CityName
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    is_default: bool = False

    @field_validator("lat", "lng", mode="before")
    @classmethod
    def _require_finite_number(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("coordinate must be a number")
        if not math.isfinite(value):
            raise ValueError("coordinate must be finite")
        return value

    @field_validator("is_default", mode="before")
    @classmethod
    def _require_bool(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise ValueError("is_default must be a boolean")
        return value


class AddressResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    city: CityName
    lat: float
    lng: float
    is_default: bool
