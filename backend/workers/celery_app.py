"""Celery: runs slow work (agent runs, later) outside the API process.

Start a worker:  uv run celery -A workers.celery_app worker --loglevel=info

Redis plays two roles: the broker (queue of jobs waiting) and the result
backend (where a finished job's return value is kept for a while).
"""

from typing import Any

import redis
from celery import Celery, signals

from api.config import get_settings
from services import logs
from workers import heartbeat

settings = get_settings()

celery_app = Celery(
    "multi_agent_system",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["workers.tasks"],
)

celery_app.conf.update(
    # JSON only: never pickle, which can run code hidden in a message.
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # Remove a job from the queue only after it finishes, not when a worker picks it up.
    # If the worker crashes mid-job, the job goes back on the queue instead of vanishing.
    # Caveat with Redis: a job still unacknowledged after the visibility timeout is handed
    # out again, so it is set here, above the run deadline (40 min, runner.Pipeline): a
    # job still running is never given to a second worker. A redelivered job is counted,
    # and dropped after a few (workers/tasks.py MAX_DELIVERIES).
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    broker_transport_options={"visibility_timeout": 3600},
    result_backend_transport_options={"visibility_timeout": 3600},
    # On a deploy, running jobs get this long to stop by themselves: the shutdown signal
    # (workers/tasks.py) hands their runs back, and each stops at its next event
    worker_soft_shutdown_timeout=20,
    # Threads, not the default prefork pool. Prefork breaks on macOS (Python starts child
    # processes with "spawn" there, and Celery's fast task setup assumes "fork").
    # Agent jobs mostly wait on the network (LLM, GitHub, Docker), which threads handle well.
    # Celery's hard time limits only work with prefork, so the run deadline is our own
    # (runner.Lease, checked at every event).
    worker_pool="threads",
    # Two runs at a time, whatever the host's CPU count (Celery's default): each run holds
    # a repo clone, a sandbox and model calls, and a launch burst must queue, not pile up.
    worker_concurrency=2,
    # Agent jobs are long: each worker takes one job at a time
    # instead of reserving a batch it can't start yet.
    worker_prefetch_multiplier=1,
    result_expires=3600,  # keep results for 1 hour
    broker_connection_retry_on_startup=True,
)


@signals.setup_logging.connect
def _logging(**_: Any) -> None:
    """Our log format (services/logs.py) instead of Celery's own."""
    logs.configure(settings.log_format)


@signals.task_prerun.connect
def _task_fields(task_id: str | None = None, args: Any = None, **_: Any) -> None:
    logs.clear_fields()
    first = args[0] if args else None
    logs.set_fields(task_id=task_id, **({"ticket": first} if isinstance(first, str) else {}))


@signals.task_postrun.connect
def _clear_fields(**_: Any) -> None:
    logs.clear_fields()


@signals.worker_ready.connect
def _start_heartbeat(**_: Any) -> None:
    heartbeat.start(
        redis.Redis.from_url(settings.redis_url, socket_timeout=5),
        lambda job: celery_app.send_task(job),
    )
