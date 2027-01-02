"""runner.py's adapters on a real Workspace (the `origin` git fixture), agents faked."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agents.gate import GateResult
from agents.loop import AgentLoopError
from agents.planner import Plan
from agents.repo_tools import RepoTools
from agents.reviewer import Review
from llm_router.budget import BudgetExceededError
from orchestrator import runner
from tests.test_planner import GOOD_PLAN, SPEC
from tests.test_workspace import git, origin  # noqa: F401  (origin is a fixture)

PLAN = Plan.model_validate(GOOD_PLAN)
BRANCH = "agent/KAN-4"


@pytest.fixture
def pipeline(origin: str, monkeypatch: pytest.MonkeyPatch) -> runner.Pipeline:  # noqa: F811
    monkeypatch.setattr(runner, "project_rules", lambda factory, project_id: [])  # no database
    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    return runner.Pipeline(None, None, None, 1, repo_url=origin)  # type: ignore[arg-type]


def remote(pipeline: runner.Pipeline) -> Path:
    return Path(pipeline.repo_url.removeprefix("file://"))


def branch_on_origin(pipeline: runner.Pipeline) -> str:
    """Push a branch with one developer commit; return the planned (base) commit."""
    from services.workspace import Workspace

    with Workspace.clone(pipeline.repo_url) as ws:
        base = ws.head_sha()
        ws.create_branch(BRANCH)
        (ws.path / "a.ts").write_text("x\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "dev", cwd=ws.path)
        ws.push(BRANCH)
    return base


def stuck(*_args: Any, **_kwargs: Any) -> Any:
    raise AgentLoopError("no valid answer after 60 tool calls")


def test_developer_loop_error_becomes_needs_human(
    pipeline: runner.Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stuck developer crashed the run with no Jira comment [F-10]."""
    monkeypatch.setattr(runner, "develop_ticket", stuck)
    with runner.Workspace.clone(pipeline.repo_url) as ws:
        base = ws.head_sha()
    dev, branch, head = runner.make_code(pipeline, "KAN-4", SPEC, PLAN, base, 1)
    assert dev.problem == "The developer couldn't finish: no valid answer after 60 tool calls"
    assert (branch, head) == (BRANCH, "")
    assert BRANCH not in git("branch", "--list", cwd=remote(pipeline))  # nothing pushed


def test_a_fix_round_must_pass_the_whole_gate(
    pipeline: runner.Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review fix used to pass on the checks alone: the scans and the build, which
    verify ran, were skipped [F-68]."""
    base = branch_on_origin(pipeline)
    gates: list[str] = []

    def gate(tools: RepoTools, ws: Any, since: str, deletions: set[str]) -> GateResult:
        gates.append(since)
        return GateResult(passed={"secrets": False}, failures=["secrets: a.ts: API key"])

    def develop(*_args: Any, check: Any, **_kwargs: Any) -> Any:
        assert check() == ["secrets: a.ts: API key"]  # what the fix's finish must clear
        raise AgentLoopError("gave up")

    monkeypatch.setattr(runner, "run_gate", gate)
    monkeypatch.setattr(runner, "develop_ticket", develop)
    review = Review.model_validate(
        {
            "verdict": "changes_requested",
            "summary": "x",
            "issues": [{"path": "a.ts", "problem": "p", "fix": "f"}],
            "criteria_check": [{"number": 1, "met": False, "test": ""}],
        }
    )
    dev, _ = runner.make_fix(pipeline, "KAN-4", SPEC, PLAN, review, BRANCH, 1, base_sha=base)
    assert gates == [base] and dev.problem


def test_a_stuck_fix_round_becomes_needs_human(
    pipeline: runner.Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch_on_origin(pipeline)
    before = git("rev-parse", BRANCH, cwd=remote(pipeline))
    monkeypatch.setattr(runner, "develop_ticket", stuck)
    review = Review.model_validate(
        {
            "verdict": "changes_requested",
            "summary": "x",
            "issues": [{"path": "a.ts", "problem": "p", "fix": "f"}],
            "criteria_check": [{"number": 1, "met": False, "test": ""}],
        }
    )
    dev, head = runner.make_fix(pipeline, "KAN-4", SPEC, PLAN, review, BRANCH, 1)
    assert dev.problem.startswith("The developer couldn't finish") and head == ""
    assert git("rev-parse", BRANCH, cwd=remote(pipeline)) == before


@contextmanager
def start_agent(role: str) -> Iterator[int]:
    yield 1


@pytest.mark.parametrize(
    "error",
    [
        json.JSONDecodeError("cut off", "{", 1),
        BudgetExceededError(Decimal(50), Decimal(50)),
        TypeError("x"),
    ],
)
def test_qa_unexpected_exception_still_pushes(
    pipeline: runner.Pipeline, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A QA hiccup threw away a branch that passed every check [F-07]."""
    base = branch_on_origin(pipeline)
    monkeypatch.setattr(
        runner,
        "run_gate",
        lambda tools, ws, base, deletions: GateResult(passed={"lint": True}, failures=[]),
    )

    def broken_qa(router: Any, spec: Any, plan: Any, ws: Any, **_: Any) -> Any:
        (ws.path / "e2e").mkdir()
        (ws.path / "e2e/half.spec.ts").write_text("test(\n")  # QA's unfinished work
        raise error

    monkeypatch.setattr(runner, "qa_ticket", broken_qa)
    result = runner.make_verify(
        pipeline, "KAN-4", SPEC, PLAN, BRANCH, base, start_agent, lambda _id: lambda k, d: None
    )
    assert result.qa is None and not result.problem
    assert result.head_sha == git("rev-parse", BRANCH, cwd=remote(pipeline)).strip()
    files = git("ls-tree", "-r", "--name-only", BRANCH, cwd=remote(pipeline))
    assert "a.ts" in files and "e2e/half.spec.ts" not in files
