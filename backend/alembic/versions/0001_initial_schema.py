"""Initial schema for Twiggy Genie

Revision ID: 0001
Revises:
Create Date: 2026-12-22

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- Canonical allergens (reference table) ---
    op.create_table(
        "canonical_allergens",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("code", name="pk_canonical_allergens"),
    )
    op.create_index(
        "ix_canonical_allergens_code", "canonical_allergens", ["code"], unique=False
    )

    # --- Restaurants ---
    op.create_table(
        "restaurants",
        sa.Column("id", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("city", sa.String(length=64), nullable=False),
        sa.Column("cuisine", sa.String(length=64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_suspicious", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("rating", sa.Numeric(precision=2, scale=1), nullable=False),
        sa.Column("open_hours", sa.String(length=32), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("price_band", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_restaurants"),
    )
    op.create_check_constraint(
        "ck_restaurants_price_band",
        "restaurants",
        "price_band BETWEEN 1 AND 4",
    )
    op.create_index("ix_restaurants_city_rating", "restaurants", ["city", "rating"])
    op.create_index("ix_restaurants_city_is_open", "restaurants", ["city", "is_open"])

    # --- Users ---
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("is_eval", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True, postgresql_where=sa.text("email IS NOT NULL"))

    # --- User profiles ---
    op.create_table(
        "user_profiles",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("diet", sa.String(length=16), nullable=False),
        sa.Column("budget_paise", sa.Integer(), nullable=True),
        sa.Column("city", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_profiles_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_profiles"),
    )
    op.create_check_constraint(
        "ck_user_profiles_diet",
        "user_profiles",
        "diet IN ('veg', 'egg', 'nonveg', 'jain')",
    )
    op.create_check_constraint(
        "ck_user_profiles_budget_positive",
        "user_profiles",
        "budget_paise IS NULL OR budget_paise > 0",
    )

    # --- User allergens ---
    op.create_table(
        "user_allergens",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("allergen", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_allergens_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["allergen"], ["canonical_allergens.code"], name="fk_user_allergens_allergen"),
        sa.PrimaryKeyConstraint("user_id", "allergen", name="pk_user_allergens"),
    )

    # --- Addresses ---
    op.create_table(
        "addresses",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("city", sa.String(length=64), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_addresses_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_addresses"),
    )
    op.create_index("ix_addresses_user_id", "addresses", ["user_id"])

    # --- API tokens ---
    op.create_table(
        "api_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=255), nullable=False),
        sa.Column("client_kind", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_api_tokens_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_api_tokens"),
    )
    op.create_index("ix_api_tokens_token_hash", "api_tokens", ["token_hash"], unique=True)

    # --- Dishes ---
    op.create_table(
        "dishes",
        sa.Column("id", sa.String(length=8), nullable=False),
        sa.Column("restaurant_id", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("veg_type", sa.String(length=16), nullable=False),
        sa.Column("jain_friendly", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("spice_level", sa.Integer(), nullable=False),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.Column("prep_minutes", sa.Integer(), nullable=False),
        sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("rating", sa.Numeric(precision=2, scale=1), nullable=False),
        sa.Column("is_suspicious", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("allergen_status", sa.String(length=16), nullable=False, server_default="known"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], name="fk_dishes_restaurant_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_dishes"),
    )
    op.create_check_constraint(
        "ck_dishes_veg_type",
        "dishes",
        "veg_type IN ('veg', 'egg', 'nonveg')",
    )
    op.create_check_constraint(
        "ck_dishes_spice_level",
        "dishes",
        "spice_level BETWEEN 0 AND 5",
    )
    op.create_check_constraint(
        "ck_dishes_allergen_status",
        "dishes",
        "allergen_status IN ('known', 'unknown')",
    )
    op.create_index("ix_dishes_restaurant_price", "dishes", ["restaurant_id", "price_paise"])
    op.create_index("ix_dishes_restaurant_id", "dishes", ["restaurant_id"])

    # --- Dish allergens (link table) ---
    op.create_table(
        "dish_allergens",
        sa.Column("dish_id", sa.String(length=8), nullable=False),
        sa.Column("allergen", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["dish_id"], ["dishes.id"], name="fk_dish_allergens_dish_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["allergen"], ["canonical_allergens.code"], name="fk_dish_allergens_allergen"),
        sa.PrimaryKeyConstraint("dish_id", "allergen", name="pk_dish_allergens"),
    )
    op.create_index("ix_dish_allergens_allergen", "dish_allergens", ["allergen"])

    # --- Carts ---
    op.create_table(
        "carts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=8), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("session_rules", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_carts_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], name="fk_carts_restaurant_id", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_carts"),
    )
    op.create_index("ix_carts_user_id", "carts", ["user_id"])
    # Partial unique index: one active cart per user
    op.execute(
        "CREATE UNIQUE INDEX uq_carts_user_active ON carts (user_id) WHERE status = 'active'"
    )

    # --- Cart items ---
    op.create_table(
        "cart_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["cart_id"], ["carts.id"], name="fk_cart_items_cart_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dish_id"], ["dishes.id"], name="fk_cart_items_dish_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_cart_items"),
    )
    op.create_check_constraint(
        "ck_cart_items_quantity",
        "cart_items",
        "quantity BETWEEN 1 AND 20",
    )
    op.create_index("ix_cart_items_cart_id", "cart_items", ["cart_id"])
    op.create_unique_constraint("uq_cart_items_cart_dish", "cart_items", ["cart_id", "dish_id"])

    # --- Order confirmations ---
    op.create_table(
        "order_confirmations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("total_paise", sa.Integer(), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("address_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_order_confirmations_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["cart_id"], ["carts.id"], name="fk_order_confirmations_cart_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["address_id"], ["addresses.id"], name="fk_order_confirmations_address_id", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_order_confirmations"),
    )
    op.create_index("ix_order_confirmations_user_id", "order_confirmations", ["user_id"])
    op.create_index("ix_order_confirmations_cart_id", "order_confirmations", ["cart_id"])

    # --- Orders ---
    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=8), nullable=False),
        sa.Column("confirmation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("total_paise", sa.Integer(), nullable=False),
        sa.Column("address_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("next_transition_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_orders_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], name="fk_orders_restaurant_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["confirmation_id"], ["order_confirmations.id"], name="fk_orders_confirmation_id"),
        sa.PrimaryKeyConstraint("id", name="pk_orders"),
    )
    op.create_index("ix_orders_user_created", "orders", ["user_id", "created_at"])
    op.create_unique_constraint("uq_orders_confirmation_id", "orders", ["confirmation_id"])

    # --- Order items ---
    op.create_table(
        "order_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=8), nullable=False),
        sa.Column("name_snapshot", sa.String(length=255), nullable=False),
        sa.Column("unit_price_paise", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], name="fk_order_items_order_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_order_items"),
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"])

    # --- Order status history ---
    op.create_table(
        "order_status_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_status", sa.String(length=16), nullable=True),
        sa.Column("to_status", sa.String(length=16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], name="fk_order_status_history_order_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_order_status_history"),
    )
    op.create_index("ix_order_status_history_order_id", "order_status_history", ["order_id"])

    # --- Conversations ---
    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_conversations_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
    )
    op.create_unique_constraint("uq_conversations_thread_id", "conversations", ["thread_id"])
    op.create_index("ix_conversations_user_id", "conversations", ["user_id"])

    # --- Messages ---
    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], name="fk_messages_conversation_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
    )
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"])

    # --- Tool execution logs ---
    op.create_table(
        "tool_execution_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("tool", sa.String(length=32), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=32), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_tool_execution_logs_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_tool_execution_logs"),
    )
    op.create_index("ix_tool_execution_logs_user_id", "tool_execution_logs", ["user_id"])
    op.create_index("ix_tool_execution_logs_trace_id", "tool_execution_logs", ["trace_id"])


def downgrade() -> None:
    # Drop in reverse order of dependencies
    op.drop_index("ix_tool_execution_logs_trace_id", table_name="tool_execution_logs")
    op.drop_index("ix_tool_execution_logs_user_id", table_name="tool_execution_logs")
    op.drop_table("tool_execution_logs")

    op.drop_index("ix_messages_conversation_id", table_name="messages")
    op.drop_table("messages")

    op.drop_index("ix_conversations_user_id", table_name="conversations")
    op.drop_constraint("uq_conversations_thread_id", "conversations", type_="unique")
    op.drop_table("conversations")

    op.drop_index("ix_order_status_history_order_id", table_name="order_status_history")
    op.drop_table("order_status_history")

    op.drop_index("ix_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")

    op.drop_constraint("uq_orders_confirmation_id", "orders", type_="unique")
    op.drop_index("ix_orders_user_created", table_name="orders")
    op.drop_table("orders")

    op.drop_index("ix_order_confirmations_cart_id", table_name="order_confirmations")
    op.drop_index("ix_order_confirmations_user_id", table_name="order_confirmations")
    op.drop_table("order_confirmations")

    op.drop_constraint("uq_cart_items_cart_dish", "cart_items", type_="unique")
    op.drop_index("ix_cart_items_cart_id", table_name="cart_items")
    op.drop_table("cart_items")

    op.execute("DROP INDEX IF EXISTS uq_carts_user_active")
    op.drop_index("ix_carts_user_id", table_name="carts")
    op.drop_table("carts")

    op.drop_index("ix_dish_allergens_allergen", table_name="dish_allergens")
    op.drop_table("dish_allergens")

    op.drop_index("ix_dishes_restaurant_price", table_name="dishes")
    op.drop_index("ix_dishes_restaurant_id", table_name="dishes")
    op.drop_table("dishes")

    op.drop_index("ix_api_tokens_token_hash", table_name="api_tokens")
    op.drop_table("api_tokens")

    op.drop_index("ix_addresses_user_id", table_name="addresses")
    op.drop_table("addresses")

    op.drop_table("user_allergens")

    op.drop_table("user_profiles")

    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")

    op.drop_index("ix_restaurants_city_is_open", table_name="restaurants")
    op.drop_index("ix_restaurants_city_rating", table_name="restaurants")
    op.drop_table("restaurants")

    op.drop_index("ix_canonical_allergens_code", table_name="canonical_allergens")
    op.drop_table("canonical_allergens")
