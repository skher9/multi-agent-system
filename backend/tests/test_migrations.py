"""Alembic's runtime settings, checked in offline mode (prints SQL, needs no database)."""

import os
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent


def test_every_migration_runs_with_a_lock_timeout() -> None:
    env = {
        **os.environ,
        # Offline mode never connects; a URL is still required to pick the dialect
        "DATABASE_URL_TEST": "postgresql+psycopg://u:p@localhost:1/none",
    }
    done = subprocess.run(
        ["uv", "run", "alembic", "-x", "target=test", "upgrade", "head", "--sql"],  # noqa: S607
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    sql = done.stdout
    assert sql.index("BEGIN;") < sql.index("SET LOCAL lock_timeout = '5s';")
    assert sql.index("SET LOCAL lock_timeout") < sql.index("CREATE TABLE")


@pytest.mark.parametrize(
    ("email", "key"),
    [
        ("A.B+tag@Gmail.com", "ab@gmail.com"),
        ("ab@googlemail.com", "ab@gmail.com"),
        ("first.last+x@example.com", "first.last@example.com"),
        (" Someone@Example.COM ", "someone@example.com"),
        ("no-at-sign", "no-at-sign"),
        ("+only@x.com", "@x.com"),
    ],
)
def test_email_key_is_the_inbox_and_the_migrations_copy_agrees(email: str, key: str) -> None:
    """users.email_key was backfilled by a frozen copy of email_key: they must not drift."""
    import importlib.util

    from orchestrator.credits import email_key

    path = next((BACKEND / "alembic" / "versions").glob("*_reliability_and_cost.py"))
    spec = importlib.util.spec_from_file_location("reliability_and_cost", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert email_key(email) == migration.email_key(email) == key
