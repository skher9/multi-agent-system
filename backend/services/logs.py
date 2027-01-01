"""Logging for the API and the worker: one line per record, JSON in production.

Every line carries the run it belongs to (task_id, ticket, feature_id, agent_run_id) from
a context variable, so one run's lines can be pulled out of Railway's logs with a filter.
Each Celery job runs in its own thread, and a context variable is per thread, so runs on
one worker never mix their fields.
"""

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

FIELDS = ("task_id", "ticket", "feature_id", "agent_run_id")
_fields: ContextVar[dict[str, Any] | None] = ContextVar("log_fields", default=None)


def set_fields(**fields: Any) -> None:
    """Add fields to every later line of this job (the worker clears them after it)."""
    _fields.set({**(_fields.get() or {}), **fields})


def clear_fields() -> None:
    _fields.set(None)


@contextmanager
def fields(**more: Any) -> Iterator[None]:
    """These fields on every line inside the block, then the ones from before."""
    token = _fields.set({**(_fields.get() or {}), **more})
    try:
        yield
    finally:
        _fields.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **(_fields.get() or {}),
        }
        if record.exc_info:
            line["traceback"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


class TextFormatter(logging.Formatter):
    """For a terminal: the usual line, with the run's fields on the end."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        extra = " ".join(f"{k}={v}" for k, v in (_fields.get() or {}).items())
        return f"{text} [{extra}]" if extra else text


def configure(fmt: str, level: int = logging.INFO) -> None:
    """Send every logger's records to stderr as one line each. Safe to call twice."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        JsonFormatter()
        if fmt == "json"
        else TextFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
