"""reliability and cost: estimated llm_calls, sandbox time, one inbox's free runs

- llm_calls.estimated: attempts OpenRouter may bill without a cost (the router's estimate)
- ix_llm_calls_created_at: the daily budget sums the last 24 hours before every call
- sandbox_usage: each cloud sandbox's life, for the daily sandbox-minutes cap
- users.email_key: the inbox behind an email, so aliases share free runs (backfilled)
- features.pr_url, features.last_node: copies from run_events for the board (backfilled)

Revision ID: b7e4c2a9d513
Revises: b7e4c2d9a051
Create Date: 2027-01-01 20:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e4c2a9d513"
down_revision: str | Sequence[str] | None = "b7e4c2d9a051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOTLESS = {"gmail.com": "gmail.com", "googlemail.com": "gmail.com"}


def email_key(email: str) -> str:
    """A frozen copy of orchestrator.credits.email_key (a migration must not change when
    app code does); tests/test_migrations.py checks the two agree."""
    email = email.strip().lower()
    name, at, domain = email.rpartition("@")
    if not at or not name:
        return email
    name = name.split("+", 1)[0]
    if domain in DOTLESS:
        name, domain = name.replace(".", ""), DOTLESS[domain]
    return f"{name}@{domain}"


def upgrade() -> None:
    op.add_column(
        "llm_calls",
        sa.Column("estimated", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_index("ix_llm_calls_created_at", "llm_calls", ["created_at"])
    op.create_table(
        "sandbox_usage",
        sa.Column("seconds", sa.Numeric(precision=10, scale=1), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sandbox_usage")),
    )
    op.create_index("ix_sandbox_usage_created_at", "sandbox_usage", ["created_at"])
    op.add_column("users", sa.Column("email_key", sa.String(length=320), nullable=True))
    op.create_index(op.f("ix_users_email_key"), "users", ["email_key"])
    op.add_column("features", sa.Column("pr_url", sa.Text(), nullable=True))
    op.add_column("features", sa.Column("last_node", sa.String(length=64), nullable=True))
    if op.get_context().as_sql:
        return  # --sql prints the schema change; the backfill needs the rows, so run it live
    users = sa.table("users", sa.column("id", sa.BigInteger()), sa.column("email", sa.String()))
    connection = op.get_bind()
    for user_id, email in connection.execute(sa.select(users.c.id, users.c.email)):
        connection.execute(
            sa.text("UPDATE users SET email_key = :key WHERE id = :id"),
            {"key": email_key(email), "id": user_id},
        )
    connection.execute(
        sa.text(
            """
            UPDATE features f SET
              pr_url = (SELECT e.data->>'pr_url' FROM run_events e
                        WHERE e.feature_id = f.id AND e.data ? 'pr_url'
                        ORDER BY e.id DESC LIMIT 1),
              last_node = (SELECT e.data->>'node' FROM run_events e
                           WHERE e.feature_id = f.id AND e.kind = 'node_started'
                           ORDER BY e.id DESC LIMIT 1)
            """
        )
    )


def downgrade() -> None:
    op.drop_column("features", "last_node")
    op.drop_column("features", "pr_url")
    op.drop_index(op.f("ix_users_email_key"), table_name="users")
    op.drop_column("users", "email_key")
    op.drop_index("ix_sandbox_usage_created_at", table_name="sandbox_usage")
    op.drop_table("sandbox_usage")
    op.drop_index("ix_llm_calls_created_at", table_name="llm_calls")
    op.drop_column("llm_calls", "estimated")
