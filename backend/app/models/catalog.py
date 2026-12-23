"""Catalog models: allergens, restaurants, dishes."""
from datetime import datetime
from typing import List

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import BOOLEAN, UUID
from sqlalchemy.orm import Mapped, relationship

from app.db.base import Base


class CanonicalAllergen(Base):
    """Reference table of canonical allergen codes (7 values from dataset)."""
    __tablename__ = "canonical_allergens"

    code: Mapped[str] = Column(String(32), primary_key=True)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = Column(String(8), primary_key=True)
    name: Mapped[str] = Column(String(255), nullable=False)
    city: Mapped[str] = Column(String(64), nullable=False)
    cuisine: Mapped[str] = Column(String(64), nullable=False)
    description: Mapped[str] = Column(Text, nullable=False)
    is_suspicious: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="false")
    lat: Mapped[float] = Column(Float, nullable=False)
    lng: Mapped[float] = Column(Float, nullable=False)
    rating: Mapped[float] = Column(Numeric(2, 1), nullable=False)
    open_hours: Mapped[str] = Column(String(32), nullable=False)
    is_open: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="true")
    price_band: Mapped[int] = Column(Integer, nullable=False)

    dishes: Mapped[List["Dish"]] = relationship("Dish", back_populates="restaurant", cascade="all, delete-orphan")

    __table_args__ = (
        CheckConstraint("price_band BETWEEN 1 AND 4", name="ck_restaurants_price_band"),
    )


class Dish(Base):
    __tablename__ = "dishes"

    id: Mapped[str] = Column(String(8), primary_key=True)
    restaurant_id: Mapped[str] = Column(String(8), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = Column(String(255), nullable=False)
    veg_type: Mapped[str] = Column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="false")
    spice_level: Mapped[int] = Column(Integer, nullable=False)
    price_paise: Mapped[int] = Column(Integer, nullable=False)
    prep_minutes: Mapped[int] = Column(Integer, nullable=False)
    is_available: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="true")
    rating: Mapped[float] = Column(Numeric(2, 1), nullable=False)
    is_suspicious: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="false")
    allergen_status: Mapped[str] = Column(String(16), nullable=False, server_default="known")

    restaurant: Mapped["Restaurant"] = relationship("Restaurant", back_populates="dishes")
    dish_allergens: Mapped[List["DishAllergen"]] = relationship(
        "DishAllergen", back_populates="dish", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')", name="ck_dishes_veg_type"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="ck_dishes_spice_level"),
        CheckConstraint("allergen_status IN ('known', 'unknown')", name="ck_dishes_allergen_status"),
    )


class DishAllergen(Base):
    __tablename__ = "dish_allergens"

    dish_id: Mapped[str] = Column(String(8), ForeignKey("dishes.id", ondelete="CASCADE"), primary_key=True)
    allergen: Mapped[str] = Column(String(32), ForeignKey("canonical_allergens.code"), primary_key=True)

    dish: Mapped["Dish"] = relationship("Dish", back_populates="dish_allergens")
