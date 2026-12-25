"""Identity models: users, profiles, allergens, addresses, API tokens."""
from datetime import datetime
from typing import List

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import BOOLEAN, JSONB, UUID
from sqlalchemy.orm import Mapped, relationship

from app.db.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    email: Mapped[str | None] = Column(String(255), nullable=True, unique=True)
    password_hash: Mapped[str | None] = Column(String(255), nullable=True)
    is_eval: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="false")

    profile: Mapped["UserProfile"] = relationship("UserProfile", back_populates="user", uselist=False, cascade="all, delete-orphan")
    allergens: Mapped[List["UserAllergen"]] = relationship("UserAllergen", back_populates="user", cascade="all, delete-orphan")
    addresses: Mapped[List["Address"]] = relationship("Address", back_populates="user", cascade="all, delete-orphan")
    api_tokens: Mapped[List["ApiToken"]] = relationship("ApiToken", back_populates="user", cascade="all, delete-orphan")


class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    diet: Mapped[str] = Column(String(16), nullable=False)
    budget_paise: Mapped[int | None] = Column(Integer, nullable=True)
    city: Mapped[str] = Column(String(64), nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="profile")

    __table_args__ = (
        CheckConstraint("diet IN ('veg', 'jain', 'eggetarian', 'nonveg')", name="ck_user_profiles_diet"),
        CheckConstraint("budget_paise IS NULL OR budget_paise > 0", name="ck_user_profiles_budget_positive"),
    )


class UserAllergen(Base):
    __tablename__ = "user_allergens"

    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    allergen: Mapped[str] = Column(String(32), ForeignKey("canonical_allergens.code"), primary_key=True)

    user: Mapped["User"] = relationship("User", back_populates="allergens")


class Address(Base):
    __tablename__ = "addresses"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    city: Mapped[str] = Column(String(64), nullable=False)
    lat: Mapped[float] = Column(Float, nullable=False)
    lng: Mapped[float] = Column(Float, nullable=False)
    is_default: Mapped[bool] = Column(BOOLEAN, nullable=False, server_default="false")

    user: Mapped["User"] = relationship("User", back_populates="addresses")


class ApiToken(Base):
    __tablename__ = "api_tokens"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = Column(String(255), nullable=False, unique=True)
    client_kind: Mapped[str] = Column(String(16), nullable=False)
    expires_at: Mapped[datetime] = Column(DateTime(timezone=True), nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="api_tokens")
