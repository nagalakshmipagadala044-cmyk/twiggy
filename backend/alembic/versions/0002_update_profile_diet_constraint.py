"""Update user_profiles diet check constraint to use eggetarian

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE user_profiles SET diet = 'eggetarian' WHERE diet = 'egg'"
    )
    op.drop_constraint("ck_user_profiles_diet", "user_profiles", type_="check")
    op.create_check_constraint(
        "ck_user_profiles_diet",
        "user_profiles",
        "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE user_profiles SET diet = 'egg' WHERE diet = 'eggetarian'"
    )
    op.drop_constraint("ck_user_profiles_diet", "user_profiles", type_="check")
    op.create_check_constraint(
        "ck_user_profiles_diet",
        "user_profiles",
        "diet IN ('veg', 'egg', 'nonveg', 'jain')",
    )
