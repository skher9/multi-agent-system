"""Free runs: each account may start settings.free_runs runs; the owner has no limit."""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from api.auth import User
from api.config import get_settings
from api.main import app
from db.models import Feature, Project
from orchestrator.credits import refund_job, unlimited
from orchestrator.projects import ensure_user, record_demo_run
from orchestrator.records import STALE_AFTER, ensure_project, start_delivery
from services.workspace import github_remote
from tests.test_own_project import act_as, factory, test_db_url, users  # noqa: F401  (fixtures)
from workers.celery_app import celery_app

client = TestClient(app)
pytestmark = pytest.mark.skipif(test_db_url is None, reason="DATABASE_URL_TEST not set")


@pytest.fixture
def queue(
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> Iterator[list[str]]:
    """Jobs queued (their tickets), on a demo project of this test's own."""
    sent: list[str] = []
    repo = f"test-owner/demo-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(
        celery_app,
        "send_task",
        lambda name, args, task_id: sent.append(args[0]) or SimpleNamespace(id=task_id),
    )
    monkeypatch.setattr(get_settings(), "agent_repo", repo)
    monkeypatch.setattr(get_settings(), "free_runs", 2)
    monkeypatch.setattr(get_settings(), "agent_owner_email", "owner@example.com")
    # Made up front, as the live demo's is: two first requests at once could make two
    ensure_project(
        factory, owner_email="owner@example.com", name="demo", repo_url=github_remote(repo)
    )
    yield sent
    with factory.begin() as session:  # its features go with it
        session.execute(delete(Project).where(Project.code_repo_url == github_remote(repo)))


def own(factory: sessionmaker[Session], user: User, *tickets: str) -> None:  # noqa: F811
    """These demo tickets were written by this user, so they may run them."""
    user_id = ensure_user(factory, user.id, user.email)
    for ticket in tickets:
        record_demo_run(factory, user_id, ticket)


def test_each_account_gets_its_free_runs_then_a_clear_no(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-4", "KAN-5", "KAN-6")
    assert client.get("/me/credits").json() == {"left": 2, "total": 2}
    assert client.post("/runs", json={"ticket": "KAN-4"}).status_code == 202
    assert client.post("/runs", json={"ticket": "KAN-5"}).status_code == 202
    refused = client.post("/runs", json={"ticket": "KAN-6"})
    assert refused.status_code == 403
    assert "used your 2 free runs" in refused.json()["detail"]
    assert queue == ["KAN-4", "KAN-5"]
    assert client.get("/me/credits").json() == {"left": 0, "total": 2}

    act_as(users[1])  # another account has its own runs
    assert client.get("/me/credits").json() == {"left": 2, "total": 2}


def test_a_run_that_cant_be_queued_is_given_back(
    users: list[User],  # noqa: F811
    queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-4")

    def broken(name: str, args: list[Any], task_id: str) -> None:
        raise ConnectionError("redis down")

    monkeypatch.setattr(celery_app, "send_task", broken)
    with pytest.raises(ConnectionError):
        client.post("/runs", json={"ticket": "KAN-4"})
    assert client.get("/me/credits").json() == {"left": 2, "total": 2}


def test_the_owner_has_no_limit(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = User(id=users[0].id, email="Owner@Example.com", name="Owner", email_verified=True)
    act_as(owner)
    for n in range(3):
        assert client.post("/runs", json={"ticket": f"KAN-{n + 1}"}).status_code == 202
    assert client.get("/me/credits").json() == {"left": None, "total": 2}


def test_unlimited_only_for_the_configured_owner() -> None:
    assert unlimited("a@x.com", "A@X.com")
    assert not unlimited("a@x.com", None)
    assert not unlimited("a@x.com", "")
    assert not unlimited("b@x.com", "a@x.com")


class FakeJira:
    made: list[tuple[str, str, list[str]]] = []

    def create_ticket(self, project: str, summary: str, description: Any, labels: list[str]) -> str:
        FakeJira.made.append((project, summary, labels))
        return f"KAN-{900 + len(FakeJira.made)}"

    def close(self) -> None:
        pass


def test_a_new_ticket_is_written_run_and_owned_by_its_author_only(
    users: list[User],  # noqa: F811
    queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    import api.routes.runs as runs

    FakeJira.made.clear()
    monkeypatch.setattr(runs, "demo_jira", lambda settings: FakeJira())
    monkeypatch.setattr(get_settings(), "jira_project_key", "KAN")
    body = {"title": "Add a contact page", "details": "A form with name and email that thanks you"}
    started = client.post("/runs/new", json=body)
    assert started.status_code == 202
    ticket = started.json()["ticket"]
    assert FakeJira.made == [("KAN", "Add a contact page", ["visitor-request"])]
    assert queue == [ticket]
    assert client.get("/me/credits").json()["left"] == 1

    act_as(users[1])  # someone else can't run the author's ticket, and nothing is used up
    refused = client.post("/runs", json={"ticket": ticket})
    assert (
        refused.status_code == 403
        and "belong to the account that wrote them" in refused.json()["detail"]
    )
    assert client.get("/me/credits").json()["left"] == 2

    act_as(users[0])  # the author can run it again
    assert client.post("/runs", json={"ticket": ticket}).status_code == 202


def test_a_ticket_already_running_is_refused_without_using_a_run(
    users: list[User],  # noqa: F811
    queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    import api.routes.runs as runs

    own(factory, users[0], "KAN-7")
    monkeypatch.setattr(runs, "demo_project_id", lambda session, settings: 1)
    monkeypatch.setattr(runs, "is_running", lambda session, project_id, ticket: True)
    refused = client.post("/runs", json={"ticket": "KAN-7"})
    assert refused.status_code == 409 and "already running" in refused.json()["detail"]
    assert queue == [] and client.get("/me/credits").json()["left"] == 2


def test_a_double_click_uses_one_run(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-4")
    for _ in range(2):  # the second replaces the first job before any worker took it
        assert client.post("/runs", json={"ticket": "KAN-4"}).status_code == 202
    assert client.get("/me/credits").json()["left"] == 1


def test_concurrent_double_posts_use_one_run(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-4")
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: client.post("/runs", json={"ticket": "KAN-4"}), range(2)))
    assert [c.status_code for c in codes] == [202, 202]
    assert client.get("/me/credits").json()["left"] == 1


def test_a_refund_happens_once_and_never_after_a_redelivery(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-4", "KAN-5")
    first = client.post("/runs", json={"ticket": "KAN-4"}).json()["job_id"]
    second = client.post("/runs", json={"ticket": "KAN-5"}).json()["job_id"]
    assert client.get("/me/credits").json()["left"] == 0
    with factory() as session:
        features = {
            f.jira_key: f.id
            for f in session.scalars(
                select(Feature).where(Feature.last_task_id.in_([first, second]))
            )
        }
    start_delivery(factory, features["KAN-4"], first)
    assert refund_job(factory, first) and not refund_job(factory, first)
    start_delivery(factory, features["KAN-5"], second)
    start_delivery(factory, features["KAN-5"], second)  # handed out again: it ran before
    assert not refund_job(factory, second)
    assert client.get("/me/credits").json()["left"] == 1


def test_run_on_a_paused_ticket_is_409(
    users: list[User],  # noqa: F811
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    own(factory, users[0], "KAN-8")
    job = client.post("/runs", json={"ticket": "KAN-8"}).json()["job_id"]
    with factory.begin() as session:
        feature = session.scalars(select(Feature).where(Feature.last_task_id == job)).one()
        feature.status = "waiting_for_plan_approval"
    refused = client.post("/runs", json={"ticket": "KAN-8"})
    assert refused.status_code == 409 and "plan waiting" in refused.json()["detail"]
    assert queue == ["KAN-8"] and client.get("/me/credits").json()["left"] == 1
    with factory.begin() as session:  # a deploy interrupted it: its job resumes it
        session.scalars(
            select(Feature).where(Feature.last_task_id == job)
        ).one().status = "interrupted"
    refused = client.post("/runs", json={"ticket": "KAN-8"})
    assert refused.status_code == 409 and "resuming" in refused.json()["detail"]
    assert client.get("/me/credits").json()["left"] == 1
    with factory.begin() as session:  # its requeued job was lost: the ticket can run again
        old = func.now() - STALE_AFTER - timedelta(minutes=1)
        session.execute(update(Feature).where(Feature.last_task_id == job).values(updated_at=old))
    assert client.post("/runs", json={"ticket": "KAN-8"}).status_code == 202


def test_no_runs_left_writes_no_ticket(
    users: list[User],  # noqa: F811
    queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    import api.routes.runs as runs

    FakeJira.made.clear()
    monkeypatch.setattr(runs, "demo_jira", lambda settings: FakeJira())
    monkeypatch.setattr(get_settings(), "jira_project_key", "KAN")
    monkeypatch.setattr(get_settings(), "free_runs", 0)
    body = {"title": "Add a contact page", "details": "A form with name and email that thanks you"}
    refused = client.post("/runs/new", json=body)
    assert refused.status_code == 403 and FakeJira.made == [] and queue == []


def test_a_take_waiting_on_the_lock_sees_the_run_taken_before_it(
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """Two clicks at once with one run left: the second waits on the first's lock, then
    counts what the first committed (not a copy of the row read before the lock)."""
    import time

    from db.models import User as UserRow
    from orchestrator.credits import _take, take_run

    email = f"race-{uuid.uuid4().hex}@example.com"
    with factory.begin() as session:
        row = UserRow(email=email, email_key=email, runs_used=1)
        session.add(row)
        session.flush()
        user_id = row.id
    try:
        first = factory()
        first.begin()
        assert _take(first, user_id, 2)  # the last run, not committed yet
        with ThreadPoolExecutor(1) as pool:
            second = pool.submit(take_run, factory, user_id, 2)
            time.sleep(1)
            assert not second.done()  # waiting on the first's lock
            first.commit()
            assert second.result(timeout=30) is False
        first.close()
    finally:
        with factory.begin() as session:
            session.execute(delete(UserRow).where(UserRow.id == user_id))


def test_one_inbox_shares_its_free_runs_across_aliases(
    queue: list[str],
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    """a.b+1@gmail.com and ab@gmail.com reach one inbox: together they get the free runs."""
    import uuid

    from db.models import User as UserRow

    name = f"p{uuid.uuid4().hex[:10]}"
    aliases = [
        User(id=f"auth-{uuid.uuid4().hex}", email=email, name="A")
        for email in (f"{name[:3]}.{name[3:]}+1@gmail.com", f"{name}@googlemail.com")
    ]
    try:
        act_as(aliases[0])
        own(factory, aliases[0], "KAN-4", "KAN-5")
        assert client.post("/runs", json={"ticket": "KAN-4"}).status_code == 202
        act_as(aliases[1])
        own(factory, aliases[1], "KAN-6", "KAN-7")
        assert client.get("/me/credits").json() == {"left": 1, "total": 2}
        assert client.post("/runs", json={"ticket": "KAN-6"}).status_code == 202
        assert client.post("/runs", json={"ticket": "KAN-7"}).status_code == 403
    finally:
        with factory.begin() as session:
            for alias in aliases:
                row = session.scalar(select(UserRow).where(UserRow.email == alias.email))
                if row is not None:
                    session.delete(row)


def test_visitors_stop_at_their_share_of_the_daily_budget(
    users: list[User],  # noqa: F811
    queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],  # noqa: F811
) -> None:
    import api.routes.runs as runs

    own(factory, users[0], "KAN-4")
    monkeypatch.setattr(runs, "visitor_spend_today", lambda factory, settings: Decimal("150"))
    refused = client.post("/runs", json={"ticket": "KAN-4"})
    assert refused.status_code == 429 and "used up" in refused.json()["detail"]
    assert client.get("/me/credits").json() == {"left": 2, "total": 2}  # nothing taken

    owner = User(id=users[0].id, email="owner@example.com", name="Owner", email_verified=True)
    act_as(owner)  # the owner's runs use the rest of the daily budget
    assert client.post("/runs", json={"ticket": "KAN-4"}).status_code == 202


def test_visitor_spend_counts_other_users_and_visitor_tickets_only(
    factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spend on a visitor's project counts; spend on the owner's own project doesn't."""
    import uuid

    from api.routes.runs import visitor_spend_today
    from db.models import AgentRun, Feature, LlmCall, Project, ProjectKind, Task
    from db.models import User as UserRow
    from llm_router.budget import db_visitor_spend

    settings = get_settings()
    owner_email = f"owner-{uuid.uuid4().hex}@example.com"
    monkeypatch.setattr(settings, "agent_owner_email", owner_email)
    before = visitor_spend_today(factory, settings)
    emails = [owner_email, f"visitor-{uuid.uuid4().hex}@example.com"]
    run_ids: list[int] = []
    try:
        with factory.begin() as session:
            for email, cost in zip(emails, ("7", "3"), strict=True):
                user = UserRow(email=email)
                session.add(user)
                session.flush()
                project = Project(user_id=user.id, name="p", kind=ProjectKind.NEW, status="t")
                session.add(project)
                session.flush()
                feature = Feature(project_id=project.id, title="t", status="t", jira_key="ZZ-1")
                session.add(feature)
                session.flush()
                task = Task(feature_id=feature.id, role="developer", status="t")
                session.add(task)
                session.flush()
                run = AgentRun(task_id=task.id, role="developer", model="m", status="t")
                session.add(run)
                session.flush()
                run_ids.append(run.id)
                session.add(
                    LlmCall(
                        agent_run_id=run.id,
                        model="m",
                        input_tokens=1,
                        output_tokens=1,
                        cost_inr=Decimal(cost),
                        latency_ms=1,
                    )
                )
        assert visitor_spend_today(factory, settings) == before + 3
        # The router's lookup: nothing for the owner's story, the total for a visitor's
        lookup = db_visitor_spend(factory, owner_email)
        assert lookup(run_ids[0]) is None and lookup(run_ids[1]) == before + 3
    finally:
        with factory.begin() as session:
            for email in emails:
                row = session.scalar(select(UserRow).where(UserRow.email == email))
                if row is not None:
                    session.delete(row)
