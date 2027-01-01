"""The worker's heartbeat, and the daily jobs it sets off.

A thread in the worker writes HEARTBEAT_KEY every BEAT_SECONDS with a short TTL: /health
reads it, so a dead or hung worker shows as an error instead of a silent queue. The same
beat queues each daily job once a day (the first beat to take the day's Redis key wins);
the job itself runs as an ordinary Celery task, never on this thread, so a slow job can't
stop the heartbeat. A job that fails marks its key to retry after RETRY_SECONDS.
"""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

logger = logging.getLogger(__name__)

HEARTBEAT_KEY = "worker:heartbeat"
BEAT_SECONDS = 30
HEARTBEAT_TTL_SECONDS = 90  # three missed beats: the worker is gone
DAILY_JOBS = ("reconcile_spend", "cleanup")
DAILY_KEY_SECONDS = 2 * 24 * 60 * 60
RETRY_SECONDS = 60 * 60


class Store(Protocol):
    def set(self, name: str, value: str, *, ex: int, nx: bool = False) -> Any: ...


def daily_key(job: str, day: str | None = None) -> str:
    return f"daily:{job}:{day or datetime.now(UTC).date().isoformat()}"


def beat(store: Store, enqueue: Callable[[str], Any]) -> None:
    """One heartbeat, and today's daily jobs that haven't been queued yet."""
    store.set(HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=HEARTBEAT_TTL_SECONDS)
    for job in DAILY_JOBS:
        if store.set(daily_key(job), "queued", ex=DAILY_KEY_SECONDS, nx=True):
            enqueue(job)


def job_failed(store: Store, job: str) -> None:
    """Let the beat queue it again in an hour, not every 30 s and not tomorrow."""
    store.set(daily_key(job), "failed", ex=RETRY_SECONDS)


def start(store: Store, enqueue: Callable[[str], Any]) -> threading.Thread:
    """Beat forever on a daemon thread (it dies with the worker, which is the point)."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                beat(store, enqueue)
            except Exception as exc:  # noqa: BLE001  (a Redis blip: try again next beat)
                logger.warning("heartbeat failed: %s", exc)
            stop.wait(BEAT_SECONDS)

    thread = threading.Thread(target=loop, name="heartbeat", daemon=True)
    thread.start()
    return thread
