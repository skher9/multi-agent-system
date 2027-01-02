"""The budget SQL and the one-UPDATE guards, on the real test database (F-50, F-100).

The router's budget checks only see what these queries return, so a wrong join or a
`return 0` would switch a budget off while every faked test stayed green.
"""

import threading
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, update
from sqlalchemy.orm import Session, sessionmaker

from api.auth import User
from api.config import get_settings
from api.main import app
from api.routes.runs import _spent_today
from db.models import AgentRun, Feature, LlmCall, Project, ProjectKind, Task
from db.models import User as UserRow
from llm_router.budget import db_agent_spend, db_daily_spend
from orchestrator.credits import take_run
from orchestrator.projects import ensure_user
from orchestrator.records import (
    STALE_AFTER,
    claim_feature,
    ensure_feature,
    ensure_project,
    is_running,
)
from tests.test_own_project import act_as, connect_both, factory, users  # noqa: F401  (fixtures)
from workers.celery_app import celery_app

pytestmark = pytest.mark.needs_db
client = TestClient(app)

# Records one llm_calls row on a new agent run in the project: (project, ₹, hours ago) -> run
Spend = Callable[..., int]


@pytest.fixture
def spend(db: sessionmaker[Session]) -> Spend:
    def make(project_id: int, cost_inr: str, hours_ago: float = 0) -> int:
        with db.begin() as session:
            feature = Feature(project_id=project_id, title="t", status="test")
            session.add(feature)
            session.flush()
            task = Task(feature_id=feature.id, role="developer", status="test")
            session.add(task)
            session.flush()
            run = AgentRun(task_id=task.id, role="developer", model="m", status="test")
            session.add(run)
            session.flush()
            call = LlmCall(
                agent_run_id=run.id,
                model="m",
                input_tokens=1,
                output_tokens=1,
                cost_inr=Decimal(cost_inr),
                latency_ms=1,
            )
            session.add(call)
            session.flush()
            if hours_ago:
                session.execute(
                    update(LlmCall)
                    .where(LlmCall.id == call.id)
                    .values(created_at=func.now() - timedelta(hours=hours_ago))
                )
            return run.id

    return make


def project(db: sessionmaker[Session], email: str) -> int:
    return ensure_project(db, owner_email=email, name="budget", repo_url="https://x/y.git")


def test_daily_spend_counts_only_the_last_24h(
    db: sessionmaker[Session], db_email: str, spend: Spend
) -> None:
    daily = db_daily_spend(db)
    before = daily()
    where = project(db, db_email)
    spend(where, "5", hours_ago=25)
    spend(where, "2", hours_ago=1)
    # Other rows in the shared test database count too: compare the change only
    assert daily() - before == Decimal("2")


def test_agent_spend_is_per_agent_run(
    db: sessionmaker[Session], db_email: str, spend: Spend
) -> None:
    where = project(db, db_email)
    first = spend(where, "1")
    second = spend(where, "3")
    spent = db_agent_spend(db)
    assert (spent(first), spent(second)) == (Decimal("1"), Decimal("3"))


def test_user_daily_budget_counts_only_their_own_projects(
    users: list[User],  # noqa: F811
    factory: sessionmaker[Session],  # noqa: F811
    db_email: str,
    spend: Spend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        celery_app, "send_task", lambda name, args, task_id=None: SimpleNamespace(id=task_id)
    )
    monkeypatch.setattr(get_settings(), "free_runs", 10)
    own = connect_both()["project_id"]  # user A's own project
    a = ensure_user(factory, users[0].id, users[0].email)
    b = ensure_user(factory, users[1].id, users[1].email)
    with factory.begin() as session:
        theirs = Project(user_id=b, name="b", kind=ProjectKind.EXISTING, status="ready")
        session.add(theirs)
        session.flush()
        b_project = theirs.id
    demo = project(factory, db_email)  # someone else's project, e.g. the demo

    spend(own, "3")
    spend(own, "7", hours_ago=25)  # yesterday: doesn't count
    spend(b_project, "10")
    spend(demo, "10")  # A's run on the demo is paid by the demo, not A's budget
    with factory() as session:
        assert _spent_today(session, a) == Decimal("3")

    run = {"ticket": "ACME-3", "project_id": own}
    monkeypatch.setattr(get_settings(), "user_daily_budget_inr", Decimal("3.01"))
    assert client.post("/runs", json=run).status_code == 202
    monkeypatch.setattr(get_settings(), "user_daily_budget_inr", Decimal("3"))
    assert client.post("/runs", json=run).status_code == 429


def race(times: int, attempt: Callable[[], bool]) -> list[bool]:
    """Run attempt() in `times` threads released at the same moment."""
    barrier = threading.Barrier(times)
    results: list[bool] = []
    lock = threading.Lock()

    def one() -> None:
        barrier.wait()
        won = attempt()
        with lock:
            results.append(won)

    threads = [threading.Thread(target=one) for _ in range(times)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(results) == times
    return results


def test_take_run_is_atomic_under_concurrency(db: sessionmaker[Session], db_email: str) -> None:
    user_id = ensure_user(db, f"auth-{db_email}", db_email)
    assert race(8, lambda: take_run(db, user_id, free_runs=1)).count(True) == 1
    with db() as session:
        assert session.get_one(UserRow, user_id).runs_used == 1


def test_claim_feature_is_atomic_under_concurrency(
    db: sessionmaker[Session], db_email: str
) -> None:
    feature_id = ensure_feature(db, project(db, db_email), "RACE-1")
    assert race(8, lambda: claim_feature(db, feature_id) is not None).count(True) == 1


def test_is_running_ignores_a_stale_run(db: sessionmaker[Session], db_email: str) -> None:
    where = project(db, db_email)
    feature_id = ensure_feature(db, where, "STALE-1")

    def running_since(age: timedelta) -> bool:
        with db.begin() as session:
            session.execute(
                update(Feature)
                .where(Feature.id == feature_id)
                .values(status="running", updated_at=func.now() - age)
            )
        with db() as session:
            return is_running(session, where, "STALE-1")

    assert running_since(timedelta(minutes=1)) is True
    assert running_since(STALE_AFTER + timedelta(minutes=1)) is False
