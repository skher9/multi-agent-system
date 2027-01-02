"""POST /runs, the run_ticket task, and open_pipeline's settings check. No real queue or network."""

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.config import Settings, get_settings
from api.main import app
from orchestrator.projects import NotReadyError
from orchestrator.runner import AlreadyRunningError
from orchestrator.wiring import NotConfiguredError, open_pipeline
from tests.conftest import TEST_USER
from workers import tasks
from workers.celery_app import celery_app

client = TestClient(app)


@pytest.fixture
def no_credit_check(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Starting a run without a database: every account has runs left."""
    import api.routes.runs as runs

    monkeypatch.setattr(runs, "session_factory", lambda: nullcontext)
    monkeypatch.setattr(runs, "ensure_user", lambda factory, auth_id, email: 1)
    monkeypatch.setattr(runs, "queue_job", lambda factory, feature_id, task_id, **_: None)
    monkeypatch.setattr(runs, "ensure_feature", lambda factory, project_id, ticket: 7)
    monkeypatch.setattr(runs, "_status_of", lambda session, project_id, ticket: "new")
    monkeypatch.setattr(runs, "visitor_spend_today", lambda factory, settings: Decimal(0))
    monkeypatch.setattr(runs, "record_demo_run", lambda factory, user_id, ticket: None)
    monkeypatch.setattr(runs, "_visible", lambda session, user_id, project_id: (1, True))
    monkeypatch.setattr(runs, "started_demo_run", lambda session, user_id, ticket: True)
    monkeypatch.setattr(runs, "demo_project_id", lambda session, settings: 1)
    monkeypatch.setattr(runs, "is_running", lambda session, project_id, ticket: False)
    yield


@pytest.mark.usefixtures("no_credit_check")
def test_start_run_queues_the_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, list[Any]]] = []

    def fake_send(name: str, args: list[Any], task_id: str) -> SimpleNamespace:
        sent.append((name, args))
        ids.append(task_id)
        return SimpleNamespace(id=task_id)

    ids: list[str] = []
    monkeypatch.setattr(celery_app, "send_task", fake_send)
    response = client.post("/runs", json={"ticket": "KAN-4"})
    assert response.status_code == 202
    assert response.json() == {"job_id": ids[0]}
    assert sent == [("run_ticket", ["KAN-4", False, "", None])]
    design = "https://www.figma.com/design/AbC123xyz456/Shop?node-id=1-2"
    response = client.post("/runs", json={"ticket": "KAN-4", "figma_url": f" {design} "})
    assert response.status_code == 202
    assert sent[-1] == ("run_ticket", ["KAN-4", False, design, None])


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.io/design/AbC123xyz456",
        "https://www.figma.com/design/AbC123xyz456/x javascript:alert(1)",
        "not a link",
    ],
)
@pytest.mark.usefixtures("no_credit_check")
def test_start_run_rejects_non_figma_links(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
    assert client.post("/runs", json={"ticket": "KAN-4", "figma_url": url}).status_code == 422


@pytest.mark.usefixtures("no_credit_check")
def test_plan_decision_queues_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, list[Any]]] = []
    monkeypatch.setattr(
        celery_app,
        "send_task",
        lambda name, args, task_id: sent.append((name, args)) or SimpleNamespace(id=task_id),
    )
    import api.routes.runs as runs

    monkeypatch.setattr(
        runs, "_status_of", lambda session, project_id, ticket: "waiting_for_plan_approval"
    )
    body = {"decision": "revise", "feedback": "Use the existing Button"}
    assert client.post("/runs/KAN-4/plan-decision", json=body).status_code == 202
    assert sent == [("decide_plan", ["KAN-4", body, None])]


def test_learn_queues_the_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, list[Any]]] = []
    monkeypatch.setattr(
        celery_app,
        "send_task",
        lambda name, args: sent.append((name, args)) or SimpleNamespace(id="j"),
    )
    monkeypatch.setattr(get_settings(), "agent_owner_auth_id", TEST_USER.id)
    assert client.post("/learn", json={"pr": 3}).status_code == 202
    assert client.post("/learn", json={"pr": 0}).status_code == 422
    assert sent == [("learn_from_pr", [3])]


@pytest.mark.parametrize(
    ("ticket", "body"),
    [("kan-4", {"decision": "approve"}), ("KAN-4", {"decision": "maybe"})],
)
def test_plan_decision_rejects_bad_input(
    monkeypatch: pytest.MonkeyPatch, ticket: str, body: dict[str, str]
) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
    assert client.post(f"/runs/{ticket}/plan-decision", json=body).status_code == 422


@pytest.mark.parametrize("ticket", ["kan-4", "KAN-4\n", "KAN-4/../x", "", "KAN"])
def test_start_run_rejects_bad_keys(monkeypatch: pytest.MonkeyPatch, ticket: str) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
    assert client.post("/runs", json={"ticket": ticket}).status_code == 422


def test_run_ticket_task_returns_the_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def fake_open(settings: Any, project_id: int | None = None):
        yield "pipeline"

    monkeypatch.setattr(tasks, "open_pipeline", fake_open)
    monkeypatch.setattr(
        tasks,
        "run_ticket",
        lambda p, key, approve_plan, figma_url: {
            "outcome": f"{p}:{key}:{approve_plan}:{figma_url}"
        },
    )
    assert tasks.run_ticket_task("KAN-4", True) == "pipeline:KAN-4:True:"
    assert tasks.run_ticket_task("KAN-4", False, "f") == "pipeline:KAN-4:False:f"


def test_run_ticket_task_skips_when_already_running(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def fake_open(settings: Any, project_id: int | None = None):
        yield "pipeline"

    def busy(pipeline: Any, key: str, **_: Any) -> None:
        raise AlreadyRunningError(key)

    monkeypatch.setattr(tasks, "open_pipeline", fake_open)
    monkeypatch.setattr(tasks, "run_ticket", busy)
    assert tasks.run_ticket_task("KAN-4") == "already_running"


def test_run_ticket_task_on_a_disconnected_project(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def not_ready(settings: Any, project_id: int | None = None):
        raise NotReadyError("connect both Jira and GitHub first")
        yield

    monkeypatch.setattr(tasks, "open_pipeline", not_ready)
    assert tasks.run_ticket_task("ACME-1", project_id=5) == "not_connected"


def test_open_pipeline_names_every_missing_setting() -> None:
    settings = Settings(_env_file=None, openrouter_api_key="k")  # type: ignore[call-arg]
    with pytest.raises(NotConfiguredError) as error, open_pipeline(settings):
        pass
    assert str(error.value) == (
        "DATABASE_URL, JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN, AGENT_REPO, AGENT_OWNER_EMAIL, "
        "GITHUB_TOKEN, R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET"
    )


@pytest.mark.parametrize(
    "body",
    [
        {"title": "Hi", "details": "A contact page with a form that thanks you"},
        {"title": "Add a contact page", "details": "too short"},
        {"title": "Add a contact page", "details": "x" * 4001},
    ],
)
def test_new_ticket_needs_a_real_title_and_details(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, str]
) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
    assert client.post("/runs/new", json=body).status_code == 422


def test_learn_is_owner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: pytest.fail("queued"))
    monkeypatch.setattr(get_settings(), "agent_owner_auth_id", "someone-else")
    assert client.post("/learn", json={"pr": 3}).status_code == 403


@contextmanager
def fake_pipeline(settings: Any, project_id: int | None = None):
    yield SimpleNamespace(factory=None, project_id=1)


@pytest.fixture
def job_records(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """The worker's job bookkeeping, faked: deliveries, refunds and status writes."""
    seen: dict[str, list[Any]] = {"refunds": [], "status": [], "deliveries": [2]}
    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "_factory", lambda: None)
    monkeypatch.setattr(tasks, "ensure_feature", lambda factory, project_id, key: 7)
    monkeypatch.setattr(
        tasks, "start_delivery", lambda factory, feature_id, task_id: seen["deliveries"][0]
    )
    monkeypatch.setattr(
        tasks, "refund_job", lambda factory, task_id: seen["refunds"].append(task_id) or True
    )
    monkeypatch.setattr(tasks, "claim_feature", lambda factory, feature_id: "token")
    monkeypatch.setattr(
        tasks,
        "update_feature",
        lambda factory, fid, status, run_token: seen["status"].append(status),
    )
    monkeypatch.setattr(tasks, "record_event", lambda *a, **k: None)
    return seen


@pytest.mark.parametrize(
    ("outcome", "refunded"),
    [
        ("already_running", True),
        ("blocked", True),  # the reader asked questions: nothing was built
        ("waiting_for_plan_approval", False),  # the planner's pause: the run goes on later
        ("ready_to_merge", False),
    ],
)
def test_the_credit_comes_back_only_when_nothing_was_built(
    job_records: dict[str, list[Any]], outcome: str, refunded: bool
) -> None:
    def work(pipeline: Any) -> str:
        if outcome == "already_running":
            raise AlreadyRunningError("KAN-4")
        return outcome

    assert tasks._job("job-1", "KAN-4", None, work) == outcome
    assert job_records["refunds"] == (["job-1"] if refunded else [])


def test_a_disconnected_project_gives_the_credit_back(
    job_records: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def not_ready(settings: Any, project_id: int | None = None):
        raise NotReadyError("connect both Jira and GitHub first")
        yield

    monkeypatch.setattr(tasks, "open_pipeline", not_ready)
    assert tasks._job("job-1", "ACME-1", 5, lambda p: pytest.fail("ran")) == "not_connected"
    assert job_records["refunds"] == ["job-1"]


def test_a_replaced_job_is_dropped(job_records: dict[str, list[Any]]) -> None:
    job_records["deliveries"][0] = None
    assert tasks._job("old-job", "KAN-4", None, lambda p: pytest.fail("ran")) == "superseded"
    assert job_records["refunds"] == []  # its run was given back when it was replaced


def test_redelivered_task_is_failed_after_max_deliveries(
    job_records: dict[str, list[Any]],
) -> None:
    job_records["deliveries"][0] = tasks.MAX_DELIVERIES + 1
    assert tasks._job("job-1", "KAN-4", None, lambda p: pytest.fail("ran")) == "failed"
    assert job_records["status"] == ["crash_loop"] and job_records["refunds"] == []


def test_an_interrupted_run_goes_back_on_the_queue(job_records: dict[str, list[Any]]) -> None:
    from celery.exceptions import Reject

    with pytest.raises(Reject) as rejected:
        tasks._job("job-1", "KAN-4", None, lambda p: "interrupted")
    assert rejected.value.requeue is True


def test_shutdown_interrupts_the_live_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(tasks, "interrupt_live_runs", lambda: calls.append(1) or 1)
    tasks._stop_live_runs(sig="SIGTERM")
    assert calls == [1]
