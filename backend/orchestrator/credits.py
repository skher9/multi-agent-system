"""Free runs: every account may start a few runs (settings.free_runs); the owner has no
limit. The count lives on the user's row and changes in one UPDATE, so two clicks at
once can't both take the last run.

Counted, not a balance: changing free_runs changes everyone's allowance at once.
"""

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from db.models import Feature, User


def unlimited(email: str, owner_email: str | None) -> bool:
    """The account that runs this service (AGENT_OWNER_EMAIL) has no limit."""
    return bool(owner_email) and email.lower() == (owner_email or "").lower()


def runs_left(factory: sessionmaker[Session], user_id: int, free_runs: int) -> int:
    with factory() as session:
        used = session.get_one(User, user_id).runs_used
    return max(free_runs - used, 0)


def take_run(factory: sessionmaker[Session], user_id: int, free_runs: int) -> bool:
    """Count one run if the user has one left; False if they don't."""
    with factory.begin() as session:
        return _take(session, user_id, free_runs)


def give_back_run(factory: sessionmaker[Session], user_id: int) -> None:
    """Undo take_run when the run couldn't be queued after all."""
    with factory.begin() as session:
        _give_back(session, user_id)


class NoRunsLeftError(Exception):
    """The account has used all its free runs."""


def queue_job(
    factory: sessionmaker[Session],
    feature_id: int,
    task_id: str,
    *,
    user_id: int,
    free_runs: int | None,
) -> None:
    """Record task_id as the ticket's newest job, and (free_runs given: a limited
    account) charge one free run for it. Raises NoRunsLeftError, changing nothing.

    One transaction on the locked feature row, so a double click costs one run: a job
    it replaces that never reached a worker gets its run back here (that job is then
    dropped as stale, see records.start_delivery)."""
    with factory.begin() as session:
        feature = session.scalars(
            select(Feature).where(Feature.id == feature_id).with_for_update()
        ).one()
        if feature.credit_user_id is not None and feature.task_deliveries == 0:
            _give_back(session, feature.credit_user_id)
        if free_runs is not None and not _take(session, user_id, free_runs):
            raise NoRunsLeftError
        feature.last_task_id = task_id
        feature.task_deliveries = 0
        feature.credit_user_id = user_id if free_runs is not None else None


def refund_job(factory: sessionmaker[Session], task_id: str) -> bool:
    """Give back the free run job task_id paid for, at most once, and only if the job is
    still the ticket's newest and on its first delivery (a redelivered job ran before).
    True if a run was given back."""
    with factory.begin() as session:
        feature = session.scalars(
            select(Feature)
            .where(
                Feature.last_task_id == task_id,
                Feature.credit_user_id.is_not(None),
                Feature.task_deliveries <= 1,
            )
            .with_for_update()
        ).first()
        if feature is None or feature.credit_user_id is None:
            return False
        _give_back(session, feature.credit_user_id)
        feature.credit_user_id = None
        return True


def _take(session: Session, user_id: int, free_runs: int) -> bool:
    taken = session.execute(
        update(User)
        .where(User.id == user_id, User.runs_used < free_runs)
        .values(runs_used=User.runs_used + 1)
        .returning(User.id)
    ).first()
    return taken is not None


def _give_back(session: Session, user_id: int) -> None:
    session.execute(
        update(User)
        .where(User.id == user_id, User.runs_used > 0)
        .values(runs_used=User.runs_used - 1)
    )
