import logging
from collections.abc import Callable
from typing import Any

import redis
from celery.exceptions import Reject
from celery.signals import worker_shutting_down
from sqlalchemy.orm import Session, sessionmaker

from api.config import get_settings
from db.models import EventKind
from db.session import make_session_factory
from llm_router.reconcile import reconcile
from orchestrator.checkpoints import postgres_checkpointer
from orchestrator.credits import refund_job
from orchestrator.decisions import PlanDecision
from orchestrator.projects import NotReadyError
from orchestrator.records import (
    claim_feature,
    ensure_feature,
    record_event,
    start_delivery,
    update_feature,
)
from orchestrator.retention import delete_stale_checkpoints
from orchestrator.runner import (
    AlreadyRunningError,
    NotMergedError,
    NotWaitingError,
    Pipeline,
    interrupt_live_runs,
    learn_from_pr,
    run_ticket,
)
from orchestrator.wiring import open_pipeline
from services.openrouter import OpenRouterClient
from workers import heartbeat
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)

# A job handed out this many times and still not done keeps stopping its worker (a crash,
# an out-of-memory kill): it fails instead of going round forever
MAX_DELIVERIES = 3
# Where a run ended without building anything: the account gets its free run back
# ("blocked": the reader asked questions, so the ticket needs editing first)
REFUNDED = {"already_running", "not_connected", "blocked"}


@worker_shutting_down.connect
def _stop_live_runs(**_: Any) -> None:
    """A deploy or restart: hand back every run this worker has (each stops at its next
    event and its job goes back on the queue), instead of leaving them "running"."""
    if stopped := interrupt_live_runs():
        logger.warning("shutting down: interrupted %d run(s)", stopped)


@celery_app.task(name="ping")
def ping() -> str:
    """Setup test task: proves a worker picked the job off the queue and ran it."""
    return "pong"


@celery_app.task(name="run_ticket")
def run_ticket_task(
    ticket_key: str,
    approve_plan: bool = False,
    figma_url: str = "",
    project_id: int | None = None,
) -> str:
    """One pipeline run for a Jira ticket. Returns where it ended, e.g. "blocked".
    project_id: a user's own project; None = the demo."""
    return _job(
        _task_id(run_ticket_task),
        ticket_key,
        project_id,
        lambda pipeline: run_ticket(
            pipeline, ticket_key, approve_plan=approve_plan, figma_url=figma_url
        )["outcome"],
    )


@celery_app.task(name="decide_plan")
def decide_plan_task(
    ticket_key: str, decision: dict[str, Any], project_id: int | None = None
) -> str:
    """Resume a run paused for plan approval with a human's decision."""
    answer = PlanDecision.model_validate(decision)

    def decide(pipeline: Pipeline) -> str:
        try:
            return run_ticket(pipeline, ticket_key, plan_decision=answer)["outcome"]
        except NotWaitingError:
            return "not_waiting"

    return _job(_task_id(decide_plan_task), ticket_key, project_id, decide)


def _task_id(task: object) -> str | None:
    """The running job's Celery id (None when a test calls the task directly). getattr:
    Celery's task decorator hides the Task attributes from the type checker."""
    return getattr(getattr(task, "request", None), "id", None)


def _job(
    task_id: str | None, ticket_key: str, project_id: int | None, work: Callable[[Pipeline], str]
) -> str:
    """Run one queued job: drop it if a newer job for the ticket replaced it, fail it
    after MAX_DELIVERIES, give the free run back when nothing was built, and put it back
    on the queue when the worker shut down under it."""
    try:
        with open_pipeline(get_settings(), project_id=project_id) as pipeline:
            if task_id is not None and (skip := _delivered(pipeline, ticket_key, task_id)):
                return skip
            try:
                outcome = work(pipeline)
            except AlreadyRunningError:
                outcome = "already_running"  # not a failure: the other run carries on
    except NotReadyError:
        outcome = "not_connected"  # they disconnected Jira or GitHub after starting it
    if outcome == "interrupted":
        raise Reject("the worker shut down during the run", requeue=True)
    if outcome in REFUNDED and task_id is not None:
        refund_job(_factory(), task_id)
    return outcome


def _delivered(pipeline: Pipeline, ticket_key: str, task_id: str) -> str | None:
    """Count this delivery of the job; the outcome to end with instead of running, if
    any: "superseded" (a newer job for the ticket was queued) or "failed" (too many)."""
    feature_id = ensure_feature(pipeline.factory, pipeline.project_id, ticket_key)
    deliveries = start_delivery(pipeline.factory, feature_id, task_id)
    if deliveries is None:
        return "superseded"
    if deliveries <= MAX_DELIVERIES:
        return None
    if token := claim_feature(pipeline.factory, feature_id):
        # Not "failed": that resumes, into the same checkpoint that kept crashing
        update_feature(pipeline.factory, feature_id, status="crash_loop", run_token=token)
        record_event(
            pipeline.factory,
            feature_id,
            EventKind.RUN_FAILED,
            {"error": "redelivered", "message": "The run kept stopping the server, so it ended."},
        )
    return "failed"


def _factory() -> sessionmaker[Session]:
    url = get_settings().database_url
    if url is None:
        raise RuntimeError("DATABASE_URL is not set")
    return make_session_factory(url.get_secret_value())


@celery_app.task(name="learn_from_pr")
def learn_from_pr_task(pr_number: int) -> list[str] | str:
    """Rules learned from a merged agent PR's review comments."""
    with open_pipeline(get_settings()) as pipeline:
        try:
            return learn_from_pr(pipeline, pr_number)
        except NotMergedError:
            return "not_merged"


def _daily(job: str, work: Callable[[], Any]) -> Any:
    """A daily job: on failure, logged with its traceback and retried in an hour."""
    try:
        return work()
    except Exception:
        logger.exception("daily job %s failed", job)
        heartbeat.job_failed(redis.Redis.from_url(get_settings().redis_url), job)
        raise


@celery_app.task(name="reconcile_spend")
def reconcile_spend_task() -> str:
    """Today's OpenRouter bill against our llm_calls (llm_router/reconcile.py)."""

    def work() -> str:
        settings = get_settings()
        if settings.openrouter_api_key is None or settings.database_url is None:
            return "not_configured"
        client = OpenRouterClient(settings.openrouter_api_key.get_secret_value())
        try:
            factory = make_session_factory(settings.database_url.get_secret_value())
            result = reconcile(client, factory, settings.usd_to_inr)
        finally:
            client.close()
        return "unaccounted" if result.unaccounted else "ok"

    return _daily("reconcile_spend", work)


@celery_app.task(name="cleanup")
def cleanup_task() -> int:
    """Delete old runs' checkpoints (orchestrator/retention.py)."""

    def work() -> int:
        settings = get_settings()
        if settings.database_url is None:
            return 0
        url = settings.database_url.get_secret_value()
        with postgres_checkpointer(url) as saver:
            return delete_stale_checkpoints(make_session_factory(url), saver)

    return _daily("cleanup", work)
