"""The API <-> worker contract, and what each task returns for expected stops (F-48).

The API queues jobs by name with positional args (celery_app.send_task); nothing links
a route to its task's signature. Reorder a task's parameters and the API still answers
202 while the worker fails every job, so these tests bind both sides.
"""

import ast
import inspect
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.main import app
from orchestrator.projects import NotReadyError
from orchestrator.runner import AlreadyRunningError, NotMergedError, NotWaitingError
from workers import tasks
from workers.celery_app import celery_app

API = Path(__file__).resolve().parents[1] / "api"
client = TestClient(app)


def _count(args: ast.expr | None, where: str, lists: dict[str, ast.List]) -> int:
    """How many args a call passes: a list literal, or a name bound to one in the function."""
    if args is None:
        return 0
    if isinstance(args, ast.Name) and args.id in lists:
        args = lists[args.id]
    assert isinstance(args, ast.List), f"{where}: pass args as a list literal"
    return len(args.elts)


def send_task_calls() -> list[tuple[str, str, int]]:
    """Every task the API queues: (file:line, task name, number of args). Direct
    celery_app.send_task("name", args=[...]) calls, and runs.py's queue(..., "name", args)
    helper, which sends whatever task and args it is given."""
    calls: list[tuple[str, str, int]] = []
    for path in sorted(API.rglob("*.py")):
        for func in ast.walk(ast.parse(path.read_text())):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            lists = {
                target.id: node.value
                for node in ast.walk(func)
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.List)
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(func):
                if not isinstance(node, ast.Call):
                    continue
                where = f"{path.name}:{node.lineno}"
                if isinstance(node.func, ast.Attribute) and node.func.attr == "send_task":
                    if func.name == "queue":
                        continue  # the helper itself: its callers name the task
                    name = node.args[0]
                    args = next((k.value for k in node.keywords if k.arg == "args"), None)
                elif isinstance(node.func, ast.Name) and node.func.id == "queue":
                    name, args = node.args[5], node.args[6]
                else:
                    continue
                assert isinstance(name, ast.Constant), f"{where}: name the task with a literal"
                calls.append((where, str(name.value), _count(args, where, lists)))
    return calls


def test_the_api_sends_tasks() -> None:
    assert {name for _, name, _ in send_task_calls()} >= {
        "ping",
        "run_ticket",
        "decide_plan",
        "learn_from_pr",
    }


@pytest.mark.parametrize(("where", "name", "count"), send_task_calls())
def test_every_task_the_api_sends_exists_with_matching_arguments(
    where: str, name: str, count: int
) -> None:
    assert name in celery_app.tasks, f"{where}: no task named {name!r}"
    signature = inspect.signature(celery_app.tasks[name].run)
    # Raises TypeError if the API sends more args than the task takes, or too few
    signature.bind(*range(count))


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[Any]]]:
    calls: list[tuple[str, list[Any]]] = []

    def capture(name: str, args: list[Any] | None = None) -> SimpleNamespace:
        calls.append((name, args or []))
        return SimpleNamespace(id="job-1")

    monkeypatch.setattr(celery_app, "send_task", capture)
    return calls


def test_learn_and_ping_send_arguments_their_tasks_accept(
    sent: list[tuple[str, list[Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.routes import learn

    monkeypatch.setattr(learn, "is_owner", lambda user: True)
    assert client.post("/learn", json={"pr": 7}).status_code == 202
    assert client.post("/jobs/ping").status_code == 202
    assert [name for name, _ in sent] == ["learn_from_pr", "ping"]
    for name, args in sent:
        inspect.signature(celery_app.tasks[name].run).bind(*args)
    assert sent[0][1] == [7]


@contextmanager
def fake_pipeline(*_: Any, **__: Any) -> Iterator[object]:
    yield object()


@pytest.mark.parametrize(
    ("error", "answer"),
    [
        (NotWaitingError("KAN-4"), "not_waiting"),
        (AlreadyRunningError("KAN-4"), "already_running"),
        (NotReadyError("disconnected"), "not_connected"),
    ],
)
def test_decide_plan_task_maps_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, answer: str
) -> None:
    def run_ticket(*_: Any, **__: Any) -> Any:
        raise error

    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "run_ticket", run_ticket)
    assert tasks.decide_plan_task("KAN-4", {"decision": "approve"}) == answer


def test_decide_plan_task_passes_the_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def run_ticket(pipeline: object, key: str, **kwargs: Any) -> dict[str, str]:
        seen.update(kwargs, key=key)
        return {"outcome": "in_review"}

    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "run_ticket", run_ticket)
    decision = {"decision": "revise", "feedback": "smaller"}
    assert tasks.decide_plan_task("KAN-4", decision, 3) == "in_review"
    assert seen["key"] == "KAN-4"
    assert seen["plan_decision"].model_dump(exclude_none=True) == decision


@pytest.mark.parametrize(
    ("error", "answer"),
    [(AlreadyRunningError("KAN-4"), "already_running"), (NotReadyError("x"), "not_connected")],
)
def test_run_ticket_task_maps_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, answer: str
) -> None:
    def run_ticket(*_: Any, **__: Any) -> Any:
        raise error

    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "run_ticket", run_ticket)
    assert tasks.run_ticket_task("KAN-4") == answer


def test_learn_from_pr_task_not_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    def learn(*_: Any) -> list[str]:
        raise NotMergedError("PR #7 isn't merged")

    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "learn_from_pr", learn)
    assert tasks.learn_from_pr_task(7) == "not_merged"


def test_learn_from_pr_task_returns_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "open_pipeline", fake_pipeline)
    monkeypatch.setattr(tasks, "learn_from_pr", lambda pipeline, number: [f"rule from #{number}"])
    assert tasks.learn_from_pr_task(7) == ["rule from #7"]
