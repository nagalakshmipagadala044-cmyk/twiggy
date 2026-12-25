"""Commerce models: carts, confirmations, orders."""
from datetime import datetime
from typing import List

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, relationship

from app.db.base import Base


class Cart(Base):
    __tablename__ = "carts"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    restaurant_id: Mapped[str | None] = Column(String(8), ForeignKey("restaurants.id", ondelete="SET NULL"), nullable=True)
    version: Mapped[int] = Column(Integer, nullable=False, server_default="1")
    status: Mapped[str] = Column(String(16), nullable=False, server_default="active")
    session_rules: Mapped[dict] = Column(JSONB, nullable=False, server_default="{}")

    items: Mapped[List["CartItem"]] = relationship("CartItem", back_populates="cart", cascade="all, delete-orphan")
    confirmations: Mapped[List["OrderConfirmation"]] = relationship("OrderConfirmation", back_populates="cart", cascade="all, delete-orphan")

    __table_args__ = (
        Index("uq_carts_user_active", "user_id", unique=True, postgresql_where=text("status = 'active'")),
    )


class CartItem(Base):
    __tablename__ = "cart_items"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    cart_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("carts.id", ondelete="CASCADE"), nullable=False)
    dish_id: Mapped[str] = Column(String(8), ForeignKey("dishes.id", ondelete="CASCADE"), nullable=False)
    quantity: Mapped[int] = Column(Integer, nullable=False)

    cart: Mapped["Cart"] = relationship("Cart", back_populates="items")

    __table_args__ = (
        CheckConstraint("quantity BETWEEN 1 AND 20", name="ck_cart_items_quantity"),
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
    )


class OrderConfirmation(Base):
    __tablename__ = "order_confirmations"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    cart_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("carts.id", ondelete="CASCADE"), nullable=False)
    cart_version: Mapped[int] = Column(Integer, nullable=False)
    total_paise: Mapped[int] = Column(Integer, nullable=False)
    snapshot_hash: Mapped[str] = Column(String(64), nullable=False)
    address_id: Mapped[UUID | None] = Column(UUID(as_uuid=True), ForeignKey("addresses.id", ondelete="SET NULL"), nullable=True)
    expires_at: Mapped[datetime] = Column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = Column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = Column(DateTime(timezone=True), nullable=True)

    cart: Mapped["Cart"] = relationship("Cart", back_populates="confirmations")
    order: Mapped["Order | None"] = relationship("Order", back_populates="confirmation", uselist=False)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    restaurant_id: Mapped[str] = Column(String(8), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False)
    confirmation_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("order_confirmations.id"), nullable=False, unique=True)
    status: Mapped[str] = Column(String(16), nullable=False)
    total_paise: Mapped[int] = Column(Integer, nullable=False)
    address_snapshot: Mapped[dict] = Column(JSONB, nullable=False)
    next_transition_at: Mapped[datetime | None] = Column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    items: Mapped[List["OrderItem"]] = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")
    status_history: Mapped[List["OrderStatusHistory"]] = relationship("OrderStatusHistory", back_populates="order", cascade="all, delete-orphan")
    confirmation: Mapped["OrderConfirmation"] = relationship("OrderConfirmation", back_populates="order")


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    order_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)
    dish_id: Mapped[str] = Column(String(8), nullable=False)
    name_snapshot: Mapped[str] = Column(String(255), nullable=False)
    unit_price_paise: Mapped[int] = Column(Integer, nullable=False)
    quantity: Mapped[int] = Column(Integer, nullable=False)

    order: Mapped["Order"] = relationship("Order", back_populates="items")


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"

    id: Mapped[UUID] = Column(UUID(as_uuid=True), primary_key=True)
    order_id: Mapped[UUID] = Column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)
    from_status: Mapped[str | None] = Column(String(16), nullable=True)
    to_status: Mapped[str] = Column(String(16), nullable=False)
    at: Mapped[datetime] = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    actor: Mapped[str] = Column(String(16), nullable=False)

    order: Mapped["Order"] = relationship("Order", back_populates="status_history")
