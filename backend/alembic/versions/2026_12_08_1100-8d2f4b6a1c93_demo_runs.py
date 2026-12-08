"""demo runs: who started each run on the shared demo project

Revision ID: 8d2f4b6a1c93
Revises: 5c1e9a7b2f40
Create Date: 2026-12-08 11:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8d2f4b6a1c93"
down_revision: str | Sequence[str] | None = "5c1e9a7b2f40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "demo_runs",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("ticket", sa.String(length=32), nullable=False),
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_demo_runs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demo_runs")),
    )
    op.create_index("ix_demo_runs_user_id_ticket", "demo_runs", ["user_id", "ticket"])


def downgrade() -> None:
    op.drop_index("ix_demo_runs_user_id_ticket", table_name="demo_runs")
    op.drop_table("demo_runs")
