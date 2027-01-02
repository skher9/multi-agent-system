"""Free runs: every account may start a few runs (settings.free_runs); the owner has no
limit. The count lives on the user's row; one inbox's aliases (email_key) share the
allowance, and taking a run locks their rows, so two clicks at once can't both take the
last run.

Counted, not a balance: changing free_runs changes everyone's allowance at once.
"""

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from db.models import Feature, User

# Providers that ignore dots in the name part (a.b@ and ab@ are one inbox)
DOTLESS = {"gmail.com": "gmail.com", "googlemail.com": "gmail.com"}


def email_key(email: str) -> str:
    """The inbox an email reaches: lowercased, without a +tag, and for Gmail without dots.
    Emails are verified at sign-up, so this is what stops one inbox's aliases from each
    getting the free runs. A copy lives in the migration that added users.email_key."""
    email = email.strip().lower()
    name, at, domain = email.rpartition("@")
    if not at or not name:
        return email
    name = name.split("+", 1)[0]
    if domain in DOTLESS:
        name, domain = name.replace(".", ""), DOTLESS[domain]
    return f"{name}@{domain}"


def unlimited(email: str, owner_email: str | None) -> bool:
    """The account that runs this service (AGENT_OWNER_EMAIL) has no limit."""
    return bool(owner_email) and email.lower() == (owner_email or "").lower()


def runs_left(factory: sessionmaker[Session], user_id: int, free_runs: int) -> int:
    with factory() as session:
        used = session.scalar(select(func.sum(User.runs_used)).where(_same_inbox(session, user_id)))
    return max(free_runs - (used or 0), 0)


def take_run(factory: sessionmaker[Session], user_id: int, free_runs: int) -> bool:
    """Count one run if the user's inbox has one left; False if it doesn't. Every row of
    that inbox is locked (in id order, so two requests can't deadlock) while counting, so
    two clicks at once, from one account or two aliases, can't both take the last run."""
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
    inbox = _same_inbox(session, user_id)
    # Lock the inbox's rows, then count in SQL: a count read after the lock sees the
    # runs a concurrent take committed (an ORM row loaded before the lock wouldn't)
    session.execute(select(User.id).where(inbox).order_by(User.id).with_for_update())
    used = session.scalar(select(func.coalesce(func.sum(User.runs_used), 0)).where(inbox))
    if (used or 0) >= free_runs:
        return False
    session.execute(update(User).where(User.id == user_id).values(runs_used=User.runs_used + 1))
    return True


def _same_inbox(session: Session, user_id: int) -> ColumnElement[bool]:
    """The user's row and every alias of the same inbox (email_key)."""
    key = session.scalar(select(User.email_key).where(User.id == user_id))
    return User.email_key == key if key else User.id == user_id


def _give_back(session: Session, user_id: int) -> None:
    session.execute(
        update(User)
        .where(User.id == user_id, User.runs_used > 0)
        .values(runs_used=User.runs_used - 1)
    )
