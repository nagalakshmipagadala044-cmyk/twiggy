"""Pydantic schemas for user profile and address endpoints."""
from __future__ import annotations

import math
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.allergens import AllergenCode, normalize_allergens

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]
CityName = Literal[
    "Bengaluru",
    "Mumbai",
    "Delhi",
    "Hyderabad",
    "Pune",
    "Chennai",
]
_CITY_BY_LOWER: dict[str, str] = {
    **{
        city.lower(): city
        for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai")
    },
    "bangalore": "Bengaluru",
}


def _normalize_city(value: object) -> object:
    if isinstance(value, str):
        canonical = _CITY_BY_LOWER.get(value.strip().lower())
        if canonical is not None:
            return canonical
    return value

# Keep budget_paise safely within signed 32-bit PostgreSQL INTEGER range.
MAX_BUDGET_RUPEES = 20_000_000


class ProfileUpsertRequest(BaseModel):
    diet: DietType
    allergens: list[AllergenCode] = Field(default_factory=list)
    city: CityName
    budget: int | None = Field(default=None, gt=0, le=MAX_BUDGET_RUPEES)

    @field_validator("diet", mode="before")
    @classmethod
    def _normalize_diet(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("city", mode="before")
    @classmethod
    def _normalize_city(cls, value: object) -> object:
        return _normalize_city(value)

    @field_validator("budget", mode="before")
    @classmethod
    def _require_whole_rupees(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("budget must be a whole number of rupees")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError("budget must be a whole number of rupees")
            return int(value)
        raise ValueError("budget must be a whole number of rupees")

    @field_validator("allergens", mode="before")
    @classmethod
    def _normalize_allergens(cls, value: object) -> list[str]:
        return normalize_allergens(value)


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

    @field_validator("city", mode="before")
    @classmethod
    def _normalize_city(cls, value: object) -> object:
        return _normalize_city(value)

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
