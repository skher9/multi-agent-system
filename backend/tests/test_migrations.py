"""Alembic's runtime settings, checked in offline mode (prints SQL, needs no database)."""

import os
import subprocess
from pathlib import Path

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
