"""GET /runs/{ticket}/events on the real Neon test branch (skipped without DATABASE_URL_TEST)."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from api.config import get_settings
from api.db import session_factory
from api.main import app
from db.models import EventKind, Feature, User
from db.session import make_session_factory
from orchestrator.projects import ensure_user, record_demo_run
from orchestrator.records import ensure_feature, ensure_project, record_event, update_feature
from services.workspace import github_remote
from tests.conftest import TEST_USER

test_db_url = get_settings().database_url_test
pytestmark = pytest.mark.skipif(test_db_url is None, reason="DATABASE_URL_TEST not set")
client = TestClient(app)


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    assert test_db_url is not None
    made = make_session_factory(test_db_url.get_secret_value())
    app.dependency_overrides[session_factory] = lambda: made
    yield made
    app.dependency_overrides.pop(session_factory, None)


@pytest.fixture
def ticket(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, int]]:
    """A ticket on the demo project that the test user started."""
    email = f"events-test-{uuid.uuid4().hex}@example.com"
    repo = f"o/r-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(get_settings(), "agent_owner_email", email)
    monkeypatch.setattr(get_settings(), "agent_repo", repo)
    project = ensure_project(factory, owner_email=email, name="pg", repo_url=github_remote(repo))
    key = f"EVT-{uuid.uuid4().int % 10**6}"
    record_demo_run(factory, ensure_user(factory, TEST_USER.id, TEST_USER.email), key)
    yield key, ensure_feature(factory, project, key)
    with factory.begin() as session:
        session.delete(session.scalars(select(User).where(User.email == email)).one())


def test_timeline_in_order_then_only_newer(
    ticket: tuple[str, int], factory: sessionmaker[Session]
) -> None:
    key, feature_id = ticket
    record_event(factory, feature_id, EventKind.RUN_STARTED, {"resumed": False})
    record_event(factory, feature_id, EventKind.NODE_STARTED, {"node": "fetch_ticket"})
    body = client.get(f"/runs/{key}/events").json()
    assert [e["kind"] for e in body["events"]] == ["run_started", "node_started"]
    assert body["pr_url"] is None and "cost_inr" not in body

    last = body["events"][-1]["id"]
    url = "https://github.com/o/r/pull/9"
    record_event(factory, feature_id, EventKind.NODE_FINISHED, {"node": "open_pr", "pr_url": url})
    newer = client.get(f"/runs/{key}/events", params={"after": last}).json()
    assert [e["data"]["node"] for e in newer["events"]] == ["open_pr"]
    assert newer["pr_url"] == url


def test_unknown_ticket_is_404(factory: sessionmaker[Session]) -> None:
    assert client.get("/runs/NOPE-424242/events").status_code == 404


def test_bad_ticket_key_is_422() -> None:
    assert client.get("/runs/not-a-key/events").status_code == 422


def test_recent_runs_lists_the_ticket_with_its_pr(
    ticket: tuple[str, int], factory: sessionmaker[Session]
) -> None:
    key, feature_id = ticket
    url = "https://github.com/o/r/pull/3"
    record_event(factory, feature_id, EventKind.NODE_STARTED, {"node": "open_pr"})
    record_event(factory, feature_id, EventKind.NODE_FINISHED, {"node": "open_pr", "pr_url": url})
    record_event(factory, feature_id, EventKind.NODE_STARTED, {"node": "review"})
    runs = client.get("/runs").json()
    mine = next(r for r in runs if r["ticket"] == key)
    assert mine["pr_url"] == url
    assert mine["node"] == "review"  # the box it last entered, for the stage pips
    assert "cost_inr" not in mine  # spend stays internal


def test_board_shows_the_newest_pr(ticket: tuple[str, int], factory: sessionmaker[Session]) -> None:
    """Newest by when it was recorded: as text, pull/9 sorts after pull/12."""
    key, feature_id = ticket
    for number in (9, 12):
        url = f"https://github.com/o/r/pull/{number}"
        record_event(
            factory, feature_id, EventKind.NODE_FINISHED, {"node": "open_pr", "pr_url": url}
        )
    mine = next(r for r in client.get("/runs").json() if r["ticket"] == key)
    assert mine["pr_url"].endswith("/pull/12")


def test_events_keep_the_features_board_copies(
    ticket: tuple[str, int], factory: sessionmaker[Session]
) -> None:
    """The board reads the PR and box off the feature row; an event doesn't move the
    story up the board (its updated_at stays)."""
    _, feature_id = ticket
    with factory() as session:
        before = session.get_one(Feature, feature_id).updated_at
    record_event(factory, feature_id, EventKind.NODE_STARTED, {"node": "open_pr"})
    url = "https://github.com/o/r/pull/3"
    record_event(factory, feature_id, EventKind.NODE_FINISHED, {"node": "open_pr", "pr_url": url})
    record_event(factory, feature_id, EventKind.STEP, {"text": "hi"})
    with factory() as session:
        feature = session.get_one(Feature, feature_id)
        assert (feature.pr_url, feature.last_node, feature.updated_at) == (url, "open_pr", before)


def test_timeline_links_to_ticket_repo_and_branch(
    ticket: tuple[str, int], factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "jira_base_url", "https://site.atlassian.net/")
    monkeypatch.setattr(settings, "jira_project_key", None)
    key, feature_id = ticket
    repo = settings.agent_repo
    visitor = client.get(f"/runs/{key}/events").json()  # the demo's Jira is the owner's
    assert visitor["ticket_url"] is None and visitor["project"]["board_url"] is None
    assert visitor["project"]["repo_url"] == f"https://github.com/{repo}"
    monkeypatch.setattr(settings, "agent_owner_auth_id", TEST_USER.id)
    body = client.get(f"/runs/{key}/events").json()
    assert body["ticket_url"] == f"https://site.atlassian.net/browse/{key}"
    assert body["branch_url"] is None  # nothing pushed yet
    project = key.split("-")[0]
    assert body["project"]["board_url"].endswith(f"/projects/{project}/boards")
    record_event(factory, feature_id, EventKind.NODE_FINISHED, {"node": "develop"})
    after = client.get(f"/runs/{key}/events").json()
    assert after["branch_url"] == f"https://github.com/{repo}/tree/agent/{key}"
    assert after["demo"] is True


def test_someone_elses_demo_run_is_invisible(
    ticket: tuple[str, int], factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from api.auth import User as WebUser
    from api.auth import current_user
    from workers.celery_app import celery_app

    key, feature_id = ticket
    record_event(factory, feature_id, EventKind.NODE_STARTED, {"node": "fetch_ticket"})
    stranger = WebUser(id=f"auth-{uuid.uuid4().hex}", email=f"s-{uuid.uuid4().hex}@x.com", name="S")
    app.dependency_overrides[current_user] = lambda: stranger
    try:
        assert key not in [r["ticket"] for r in client.get("/runs").json()]
        assert client.get(f"/runs/{key}/events").status_code == 404
        decision = {"decision": "reject", "feedback": ""}
        monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
        assert client.post(f"/runs/{key}/plan-decision", json=decision).status_code == 404

        owner = WebUser(
            id=stranger.id,
            email=get_settings().agent_owner_email or "",
            name="O",
            email_verified=True,
        )
        app.dependency_overrides[current_user] = lambda: owner  # the owner sees every demo run
        assert key in [r["ticket"] for r in client.get("/runs").json()]
        monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: SimpleNamespace(id="j"))
        # Only a run that waits for a decision takes one
        assert client.post(f"/runs/{key}/plan-decision", json=decision).status_code == 404
        update_feature(factory, feature_id, status="waiting_for_plan_approval")
        assert client.post(f"/runs/{key}/plan-decision", json=decision).status_code == 202
    finally:
        app.dependency_overrides[current_user] = lambda: TEST_USER
        with factory.begin() as session:
            for row in session.scalars(select(User).where(User.auth_user_id == stranger.id)):
                session.delete(row)
