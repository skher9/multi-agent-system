"""Database rows for runs: who owns the project, which feature a ticket is, which agent ran.

users -> projects -> features (one per Jira ticket) -> tasks (one per role) -> agent_runs
features -> run_events (the run's timeline)
"""

import logging
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from db.models import (
    AgentRun,
    EventKind,
    Feature,
    Project,
    ProjectKind,
    RepoRule,
    RunEvent,
    Task,
    User,
)
from llm_router.models import Role, model_for
from orchestrator.credits import email_key
from services import logs

TITLE_MAX = 200  # features.title is String(200)
# A live run heartbeats (runner.Lease) at every box and at most every 30 s while agents
# work; one quiet this long has died (some steps, like an install, send nothing for minutes).
STALE_AFTER = timedelta(minutes=30)
MAX_RULES = 20  # rules agents read per project: the newest, so the prompt stays short
RULES_SCANNED_PER_KEPT = 3  # rows read per rule kept, so old repeats can be skipped

logger = logging.getLogger(__name__)


def ensure_project(
    factory: sessionmaker[Session], *, owner_email: str, name: str, repo_url: str
) -> int:
    """Find or create the owner and their project for a repo; return the project id."""
    with factory.begin() as session:
        user = session.scalar(select(User).where(User.email == owner_email))
        if user is None:
            user = User(email=owner_email, email_key=email_key(owner_email))
            session.add(user)
            session.flush()  # sends the insert so user.id exists
        project = session.scalar(
            select(Project).where(Project.user_id == user.id, Project.code_repo_url == repo_url)
        )
        if project is None:
            project = Project(
                user_id=user.id,
                name=name,
                kind=ProjectKind.EXISTING,  # the repo already exists; agents change it
                code_repo_url=repo_url,
                status="active",
            )
            session.add(project)
            session.flush()
        return project.id


def ensure_feature(factory: sessionmaker[Session], project_id: int, jira_key: str) -> int:
    """The feature for a ticket. Re-running a ticket reuses it, so its budget adds up.
    Two requests making it at once get the same one (the insert skips on conflict)."""
    with factory.begin() as session:
        session.execute(
            insert(Feature)
            .values(project_id=project_id, jira_key=jira_key, title=jira_key, status="new")
            .on_conflict_do_nothing(constraint="uq_features_project_id_jira_key")
        )
        return session.scalars(
            select(Feature.id).where(Feature.project_id == project_id, Feature.jira_key == jira_key)
        ).one()


def claim_feature(factory: sessionmaker[Session], feature_id: int) -> str | None:
    """Mark the feature running, unless another run already is. Returns the claim's
    token (only its holder may write the status, see update_feature), or None.

    One UPDATE, so two runs racing for the same feature can't both win: Postgres makes
    the second wait for the first, then re-checks the WHERE and finds it running.
    A "running" whose run stopped sending heartbeats counts as dead after STALE_AFTER.
    """
    token = secrets.token_hex(16)
    with factory.begin() as session:
        claimed = session.scalar(
            update(Feature)
            .where(
                Feature.id == feature_id,
                or_(Feature.status != "running", Feature.updated_at < func.now() - STALE_AFTER),
            )
            .values(status="running", run_token=token)  # updated_at refreshes itself
            .returning(Feature.id)
        )
    return token if claimed is not None else None


def heartbeat(factory: sessionmaker[Session], feature_id: int, token: str) -> bool:
    """Tell the world this run is alive (updated_at = now). False if the run no longer
    holds the claim: another run took over, or the worker is shutting down."""
    with factory.begin() as session:
        alive = session.scalar(
            update(Feature)
            .where(
                Feature.id == feature_id,
                Feature.run_token == token,
                Feature.status == "running",
            )
            .values(updated_at=func.now())
            .returning(Feature.id)
        )
    return alive is not None


def interrupt(factory: sessionmaker[Session], feature_id: int, token: str) -> bool:
    """Give the claim up at once (the worker is shutting down): the feature is
    "interrupted", claimable and resumable now, and the run's next heartbeat fails."""
    with factory.begin() as session:
        given_up = session.scalar(
            update(Feature)
            .where(
                Feature.id == feature_id,
                Feature.run_token == token,
                Feature.status == "running",
            )
            .values(status="interrupted", run_token=None)
            .returning(Feature.id)
        )
    return given_up is not None


def is_running(session: Session, project_id: int, ticket: str) -> bool:
    """A run of this ticket is going on now (a "running" older than STALE_AFTER is dead)."""
    return (
        session.scalar(
            select(Feature.id).where(
                Feature.project_id == project_id,
                Feature.jira_key == ticket,
                Feature.status == "running",
                Feature.updated_at >= func.now() - STALE_AFTER,
            )
        )
        is not None
    )


def update_feature(
    factory: sessionmaker[Session],
    feature_id: int,
    *,
    status: str,
    title: str | None = None,
    run_token: str | None = None,
) -> bool:
    """Set the feature's status (and title). With run_token, only while that claim is
    still held: a run that lost its claim can't overwrite the one that took over.
    True if it was written."""
    values: dict[str, Any] = {"status": status}
    if title is not None:
        values["title"] = title[:TITLE_MAX]
    condition = [Feature.id == feature_id]
    if run_token is not None:
        condition.append(Feature.run_token == run_token)
    with factory.begin() as session:
        written = session.scalar(
            update(Feature).where(*condition).values(**values).returning(Feature.id)
        )
    return written is not None


def feature_state(factory: sessionmaker[Session], feature_id: int) -> tuple[str, int]:
    """The feature's (status, run_attempt)."""
    with factory() as session:
        feature = session.get_one(Feature, feature_id)
        return feature.status, feature.run_attempt


def next_attempt(factory: sessionmaker[Session], feature_id: int, token: str) -> int | None:
    """Count one more fresh run of the ticket; its number. None if the claim is lost."""
    with factory.begin() as session:
        attempt = session.scalar(
            update(Feature)
            .where(Feature.id == feature_id, Feature.run_token == token)
            .values(run_attempt=Feature.run_attempt + 1)
            .returning(Feature.run_attempt)
        )
    return attempt


def start_delivery(factory: sessionmaker[Session], feature_id: int, task_id: str) -> int | None:
    """A worker got job task_id for this feature: how many times it has been delivered,
    counting this one. None if a newer job was queued since (this one is stale: drop it).
    A feature from before jobs were recorded (no last_task_id) takes this job as its own."""
    with factory.begin() as session:
        deliveries = session.scalar(
            update(Feature)
            .where(
                Feature.id == feature_id,
                or_(Feature.last_task_id == task_id, Feature.last_task_id.is_(None)),
            )
            .values(last_task_id=task_id, task_deliveries=Feature.task_deliveries + 1)
            .returning(Feature.task_deliveries)
        )
    return deliveries


@contextmanager
def agent_run(factory: sessionmaker[Session], feature_id: int, role: str) -> Iterator[int]:
    """One agent's turn on a feature: yields the agent_run id, then marks it done or failed."""
    with factory.begin() as session:
        task = session.scalar(select(Task).where(Task.feature_id == feature_id, Task.role == role))
        if task is None:
            # attempts=0 explicitly: the column default only applies on insert, so a
            # new object's attempts would be None until then.
            task = Task(feature_id=feature_id, role=role, status="running", attempts=0)
            session.add(task)
        task.attempts += 1
        task.status = "running"
        session.flush()
        run = AgentRun(
            task_id=task.id,
            role=role,
            model=model_for(Role(role)),
            status="running",
            started_at=datetime.now(UTC),
        )
        session.add(run)
        session.flush()
        task_id, run_id = task.id, run.id
    try:
        with logs.fields(agent_run_id=run_id, role=role):
            yield run_id
    except BaseException:
        _finish(factory, task_id, run_id, "failed")
        raise
    _finish(factory, task_id, run_id, "done")


def _finish(factory: sessionmaker[Session], task_id: int, run_id: int, status: str) -> None:
    """Mark the agent's turn ended. Never raises: the work itself is done, and a failed
    bookkeeping write mustn't fail the node and make the agent redo (and repay) it."""
    try:
        with factory.begin() as session:
            run = session.get_one(AgentRun, run_id)
            run.status = status
            run.ended_at = datetime.now(UTC)
            session.get_one(Task, task_id).status = status
    except SQLAlchemyError:
        logger.warning("could not mark agent run %d %s", run_id, status, exc_info=True)


def record_event(
    factory: sessionmaker[Session],
    feature_id: int,
    kind: EventKind,
    data: dict[str, Any] | None = None,
    *,
    agent_run_id: int | None = None,
) -> None:
    """Add one event to the feature's timeline. Never raises: the timeline is for
    watching a run, so losing an event must not stop the run itself."""
    data = data or {}
    copies: dict[str, Any] = {}
    if kind == EventKind.NODE_STARTED:
        copies["last_node"] = data.get("node")
    if "pr_url" in data:
        copies["pr_url"] = data["pr_url"]
    try:
        with factory.begin() as session:
            session.add(
                RunEvent(feature_id=feature_id, agent_run_id=agent_run_id, kind=kind, data=data)
            )
            if copies:  # not a change to the story: its updated_at (the board's order) stays
                session.execute(
                    update(Feature)
                    .where(Feature.id == feature_id)
                    .values(**copies, updated_at=Feature.updated_at)
                )
    except SQLAlchemyError:
        logger.warning("could not record a %s event (feature %d)", kind, feature_id, exc_info=True)


def rule_key(rule: str) -> str:
    """A rule's words (any script), case-folded, without punctuation: "Use the shared
    Button." and "use the shared button" are the same rule. A rule with no word
    characters keys on itself, so it is never dropped or merged with another."""
    return " ".join(re.findall(r"\w+", rule.casefold())) or rule.strip()


def project_rules(factory: sessionmaker[Session], project_id: int) -> list[str]:
    """The project's newest MAX_RULES distinct rules learned from human reviews, as
    "rule (why)" lines. A rule saved twice in different words or case counts once (its
    newest copy), so repeats don't push older lessons out of the window."""
    with factory() as session:
        rows = session.scalars(
            select(RepoRule)
            .where(RepoRule.project_id == project_id)
            .order_by(RepoRule.id.desc())
            .limit(MAX_RULES * RULES_SCANNED_PER_KEPT)
        )
        kept: dict[str, str] = {}
        for r in rows:
            kept.setdefault(rule_key(r.rule), f"{r.rule} ({r.why})")
            if len(kept) == MAX_RULES:
                break
        return list(kept.values())


def save_rules(
    factory: sessionmaker[Session], project_id: int, rules: list[tuple[str, str]], source: str
) -> int:
    """Save (rule, why) pairs; a rule the project already has (same words, any case or
    punctuation) is skipped, and so is a repeat within the batch. Returns how many were
    new."""
    if not rules:
        return 0
    with factory.begin() as session:
        seen = {
            rule_key(r)
            for r in session.scalars(select(RepoRule.rule).where(RepoRule.project_id == project_id))
        }
        fresh = []
        for rule, why in rules:
            if (key := rule_key(rule)) not in seen:
                seen.add(key)
                fresh.append((rule, why))
        if not fresh:
            return 0
        added = session.scalars(
            insert(RepoRule)
            .values(
                [
                    {"project_id": project_id, "rule": rule, "why": why, "source": source}
                    for rule, why in fresh
                ]
            )
            .on_conflict_do_nothing(constraint="uq_repo_rules_project_id_rule")
            .returning(RepoRule.id)
        ).all()
        return len(added)
