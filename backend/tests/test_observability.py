"""Logs carry the run they belong to; the worker's heartbeat; the daily jobs it starts."""

import json
import logging
from typing import Any

import pytest

from api import health_checks
from api.config import get_settings
from services import logs
from workers import heartbeat


def format_one(formatter: logging.Formatter, exc: bool = False) -> str:
    record = logging.LogRecord("agents.loop", logging.INFO, "f.py", 1, "hello %s", ("x",), None)
    if exc:
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            record.exc_info = sys.exc_info()
    return formatter.format(record)


def test_json_lines_carry_the_runs_fields_and_traceback() -> None:
    logs.clear_fields()
    logs.set_fields(task_id="t1", ticket="KAN-4")
    with logs.fields(agent_run_id=7):
        line = json.loads(format_one(logs.JsonFormatter(), exc=True))
        assert line["message"] == "hello x" and line["level"] == "INFO"
        assert (line["task_id"], line["ticket"], line["agent_run_id"]) == ("t1", "KAN-4", 7)
        assert "ValueError: boom" in line["traceback"]
    assert "agent_run_id" not in json.loads(format_one(logs.JsonFormatter()))  # block ended
    logs.clear_fields()
    assert "ticket" not in json.loads(format_one(logs.JsonFormatter()))


def test_text_lines_end_with_the_fields() -> None:
    logs.clear_fields()
    with logs.fields(ticket="KAN-4"):
        assert format_one(logs.TextFormatter("%(message)s")) == "hello x [ticket=KAN-4]"


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, tuple[str, int]] = {}

    def set(self, name: str, value: str, *, ex: int, nx: bool = False) -> bool:
        if nx and name in self.values:
            return False
        self.values[name] = (value, ex)
        return True


def test_a_beat_writes_the_heartbeat_and_queues_each_daily_job_once() -> None:
    store, queued = FakeRedis(), []
    for _ in range(3):
        heartbeat.beat(store, queued.append)
    assert store.values[heartbeat.HEARTBEAT_KEY][1] == heartbeat.HEARTBEAT_TTL_SECONDS
    assert queued == list(heartbeat.DAILY_JOBS)


def test_a_failed_daily_job_is_retried_after_an_hour() -> None:
    store, queued = FakeRedis(), []
    heartbeat.beat(store, queued.append)
    heartbeat.job_failed(store, "cleanup")
    assert store.values[heartbeat.daily_key("cleanup")] == ("failed", heartbeat.RETRY_SECONDS)
    del store.values[heartbeat.daily_key("cleanup")]  # the hour passed: the key expired
    heartbeat.beat(store, queued.append)
    assert queued == [*heartbeat.DAILY_JOBS, "cleanup"]


def test_a_daily_task_that_fails_marks_its_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from workers import tasks

    store = FakeRedis()
    monkeypatch.setattr(tasks.redis.Redis, "from_url", lambda url: store)

    def broken() -> None:
        raise RuntimeError("OpenRouter down")

    with pytest.raises(RuntimeError):
        tasks._daily("reconcile_spend", broken)
    assert store.values[heartbeat.daily_key("reconcile_spend")][0] == "failed"


class FakeQueue:
    def __init__(self, beat: str | None, waiting: int) -> None:
        self.beat, self.waiting = beat, waiting

    def get(self, key: str) -> Any:
        assert key == heartbeat.HEARTBEAT_KEY
        return self.beat

    def llen(self, key: str) -> int:
        assert key == health_checks.CELERY_QUEUE
        return self.waiting

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("beat", "waiting", "error"),
    [("now", 0, None), (None, 0, "no worker heartbeat"), ("now", 11, "11 jobs waiting")],
)
def test_health_checks_the_worker(
    monkeypatch: pytest.MonkeyPatch, beat: str | None, waiting: int, error: str | None
) -> None:
    fake = FakeQueue(beat, waiting)
    monkeypatch.setattr(health_checks.redis.Redis, "from_url", lambda url, **kw: fake)
    if error is None:
        health_checks.check_worker(get_settings())
    else:
        with pytest.raises(RuntimeError, match=error):
            health_checks.check_worker(get_settings())
