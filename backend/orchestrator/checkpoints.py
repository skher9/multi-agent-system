"""LangGraph checkpoints in Postgres: the run's state, saved after every node.

If a run crashes, the next run of the same ticket loads the last checkpoint and
continues from the node that didn't finish, instead of starting (and paying) again.

LangGraph manages its own tables (below), not Alembic; alembic/env.py ignores them.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

CHECKPOINT_TABLES = frozenset(
    {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"}
)
CONNECT_TIMEOUT_SECONDS = 10  # Neon wakes a suspended compute in a few seconds, not minutes


def strict_serde() -> JsonPlusSerializer:
    """Loads only plain data (RunState is dicts and strings) and a short list of safe types:
    the permissive default imports and calls whatever a checkpoint names, so anyone able
    to write the checkpoint tables could run code in the worker."""
    return JsonPlusSerializer(allowed_msgpack_modules=None)


def _check(conn: Connection[DictRow]) -> None:
    """ConnectionPool.check_connection, typed for dict rows: a cheap query that raises if
    the server closed the connection, so the pool opens a new one."""
    ConnectionPool.check_connection(conn)  # type: ignore[arg-type]  (typed for tuple rows)


@contextmanager
def postgres_checkpointer(database_url: str) -> Iterator[PostgresSaver]:
    """Open a checkpointer on the given database, creating its tables the first time."""
    # The settings URL carries SQLAlchemy's driver prefix; psycopg wants plain postgresql://
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    # A small pool, not one connection held for a 25-minute run: Neon closes idle
    # connections, and check_connection replaces a dead one before it's handed out.
    # autocommit and dict_row: required by PostgresSaver (autocommit also lets its CREATE
    # INDEX CONCURRENTLY run). prepare_threshold=None: no prepared statements behind
    # Neon's PgBouncer, as in db/session.py.
    with ConnectionPool[Connection[DictRow]](
        url,
        min_size=1,
        max_size=2,
        open=True,
        check=_check,
        timeout=CONNECT_TIMEOUT_SECONDS * 3,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": None,
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
        },
    ) as pool:
        saver = PostgresSaver(pool, serde=strict_serde())
        saver.setup()  # creates or migrates its tables; safe to run every time
        yield saver
