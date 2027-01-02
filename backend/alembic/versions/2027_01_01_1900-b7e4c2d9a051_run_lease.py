"""run lease: a checkpoint thread per run, a fenced claim, and the newest queued job

Additive only: every new column is nullable or has a default.

Revision ID: b7e4c2d9a051
Revises: 8d2f4b6a1c93
Create Date: 2027-01-01 19:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e4c2d9a051"
down_revision: str | Sequence[str] | None = "8d2f4b6a1c93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "features", sa.Column("run_attempt", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("features", sa.Column("run_token", sa.String(length=32), nullable=True))
    op.add_column("features", sa.Column("last_task_id", sa.String(length=64), nullable=True))
    op.add_column(
        "features", sa.Column("task_deliveries", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("features", sa.Column("credit_user_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_features_credit_user_id_users"),
        "features",
        "users",
        ["credit_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_features_last_task_id", "features", ["last_task_id"])


def downgrade() -> None:
    op.drop_index("ix_features_last_task_id", table_name="features")
    op.drop_constraint(op.f("fk_features_credit_user_id_users"), "features", type_="foreignkey")
    for column in ("credit_user_id", "task_deliveries", "last_task_id", "run_token", "run_attempt"):
        op.drop_column("features", column)
