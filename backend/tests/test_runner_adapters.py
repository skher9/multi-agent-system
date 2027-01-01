"""The runner's real make_* adapters on a real Workspace (F-13, F-47).

The graph tests fake every make_*; here the agents are faked instead, and git is real:
a local bare repo stands in for GitHub (tests/test_workspace.py's `origin`), so commits,
summaries and pushes are checked the way a PR would show them.
"""

import json
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agents.developer import DevResult
from agents.gate import GateResult
from agents.loop import AgentLoopError
from agents.planner import Plan
from agents.qa import QaReport
from agents.repo_tools import RepoTools
from agents.reviewer import Review
from agents.ticket_reader import TicketSpec
from llm_router.budget import BudgetExceededError
from llm_router.models import Role
from orchestrator import runner
from orchestrator.routing import reviewer_tier
from services.figma import FigmaError
from services.github import PullRequest
from services.workspace import Workspace
from tests.test_gate import qa_report
from tests.test_planner import GOOD_PLAN, SPEC
from tests.test_reviewer import CHANGES
from tests.test_workspace import git, origin  # noqa: F401  (origin is a fixture)

BRANCH = "agent/KAN-4"
TWO_SUBTASKS = Plan.model_validate(
    {
        **GOOD_PLAN,
        "changes": [
            *GOOD_PLAN["changes"],
            {
                "path": "src/app/api/contact/route.ts",
                "action": "create",
                "what": "POST handler",
                "why": "Saves the message",
                "criteria": [2],
            },
        ],
        "subtasks": [
            {
                "area": "BE",
                "title": "Contact route",
                "description": "The POST handler",
                "files": ["src/app/api/contact/route.ts"],
            },
            {
                "area": "FE",
                "title": "Contact page",
                "description": "Form page",
                "files": ["src/app/contact/page.tsx"],
            },
        ],
    }
)


def bare(url: str) -> Path:
    return Path(url.removeprefix("file://"))


def remote_log(url: str, branch: str = BRANCH) -> list[str]:
    """Commit subjects on the remote branch, oldest first."""
    out = git("log", "--reverse", "--format=%s", branch, cwd=bare(url))
    return out.splitlines()


def remote_sha(url: str, branch: str = BRANCH) -> str:
    return git("rev-parse", branch, cwd=bare(url)).strip()


def has_branch(url: str, branch: str = BRANCH) -> bool:
    return bool(git("branch", "--list", branch, cwd=bare(url)).strip())


def main_sha(url: str) -> str:
    return remote_sha(url, "main")


class FakeGitHub:
    def __init__(self) -> None:
        self.opened: list[dict[str, str]] = []

    def default_branch(self, repo: str) -> str:
        return "trunk"

    def open_pull_request(self, repo: str, **kwargs: str) -> PullRequest:
        self.opened.append({"repo": repo, **kwargs})
        return PullRequest(number=9, url="https://github.com/o/r/pull/9")


def pipeline(url: str, **kwargs: Any) -> runner.Pipeline:
    return runner.Pipeline(
        None,  # type: ignore[arg-type]  (no database: project_rules is faked)
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        1,
        repo_url=url,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "project_rules", lambda factory, project_id: [])


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Every push: (branch, replace)."""
    seen: list[tuple[str, bool]] = []
    real = Workspace.push

    def push(self: Workspace, branch: str, *, replace: bool = False) -> None:
        seen.append((branch, replace))
        real(self, branch, replace=replace)

    monkeypatch.setattr(Workspace, "push", push)
    return seen


Developer = Callable[..., DevResult]


def developer(monkeypatch: pytest.MonkeyPatch, *steps: Callable[[Path], str]) -> list[Any]:
    """Fake develop_ticket: each call runs the next step on the repo folder; a step returns
    a problem ("" = none). Returns the kwargs of each call."""
    calls: list[Any] = []

    def develop(router: Any, spec: Any, plan: Any, ws: Workspace, **kwargs: Any) -> DevResult:
        calls.append(kwargs)
        problem = steps[len(calls) - 1](ws.path)
        title = kwargs["subtask"].title if kwargs.get("subtask") else "fixes"
        return DevResult(summary=f"did {title}", changed_files=["x"], problem=problem)

    monkeypatch.setattr(runner, "develop_ticket", develop)
    return calls


def write(path: str, text: str = "x\n") -> Callable[[Path], str]:
    def step(root: Path) -> str:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
        return ""

    return step


def nothing(root: Path) -> str:
    return ""


def stop(problem: str) -> Callable[[Path], str]:
    return lambda root: problem


# make_code


def test_make_code_commits_each_subtask_then_pushes_once(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    pushes: list[tuple[str, bool]],
) -> None:
    calls = developer(
        monkeypatch, write("src/app/api/contact/route.ts"), write("src/app/contact/page.tsx")
    )
    dev, branch, head = runner.make_code(
        pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, main_sha(origin), 1
    )
    assert branch == BRANCH
    assert remote_log(origin) == ["init", "KAN-4: [BE] Contact route", "KAN-4: [FE] Contact page"]
    assert head == remote_sha(origin)
    assert pushes == [(BRANCH, True)]
    # The PR's summary has a block per subtask; the second subtask heard about the first
    assert (
        dev.summary
        == "**[BE] Contact route**\ndid Contact route\n\n**[FE] Contact page**\ndid Contact page"
    )
    assert calls[1]["earlier"] == ["**[BE] Contact route**\ndid Contact route"]


def test_make_code_subtask_without_changes_keeps_the_previous_head(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    developer(monkeypatch, write("src/app/api/contact/route.ts"), nothing)
    _, _, head = runner.make_code(
        pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, main_sha(origin), 1
    )
    assert remote_log(origin) == ["init", "KAN-4: [BE] Contact route"]
    assert head == remote_sha(origin)


def test_make_code_with_no_changes_at_all_raises(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    developer(monkeypatch, nothing, nothing)
    with pytest.raises(RuntimeError, match="without changing any files"):
        runner.make_code(pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, main_sha(origin), 1)
    assert not has_branch(origin)


def test_make_code_stops_at_the_first_problem_and_pushes_nothing(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = developer(monkeypatch, stop("the route needs a database"), write("never.ts"))
    dev, branch, head = runner.make_code(
        pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, main_sha(origin), 1
    )
    assert dev.problem == "the route needs a database"
    assert (branch, head) == (BRANCH, "")
    assert len(calls) == 1  # the second subtask never ran
    assert not has_branch(origin)


def test_make_code_rerun_replaces_the_branch(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # A crashed earlier run left an unrelated agent/KAN-4 on the remote
    with Workspace.clone(origin) as ws:
        ws.create_branch(BRANCH)
        (ws.path / "stale.txt").write_text("old run\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "old run", cwd=ws.path)
        ws.push(BRANCH)
    old = remote_sha(origin)

    developer(monkeypatch, write("src/app/api/contact/route.ts"), write("src/app/contact/page.tsx"))
    _, _, head = runner.make_code(
        pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, main_sha(origin), 1
    )
    assert remote_sha(origin) == head
    assert "old run" not in remote_log(origin)
    with pytest.raises(subprocess.CalledProcessError):  # the old commit is not under it
        git("merge-base", "--is-ancestor", old, head, cwd=bare(origin))


def reviewed_branch(url: str) -> str:
    """agent/KAN-4 on the remote with one reviewed commit; returns its sha."""
    with Workspace.clone(url) as ws:
        ws.create_branch(BRANCH)
        (ws.path / "src").mkdir()
        (ws.path / "src/a.ts").write_text("v1\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "KAN-4: built", cwd=ws.path)
        ws.push(BRANCH)
    return remote_sha(url)


def test_make_fix_commits_on_top_and_pushes_without_force(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    pushes: list[tuple[str, bool]],
) -> None:
    reviewed = reviewed_branch(origin)
    pushes.clear()  # only the fix's own push counts
    calls = developer(monkeypatch, write("src/a.ts", "v2\n"))
    review = Review.model_validate(CHANGES)
    dev, head = runner.make_fix(pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, review, BRANCH, 2)
    assert calls[0]["review"] == review
    assert head == remote_sha(origin)
    parent = git("rev-parse", f"{head}^", cwd=bare(origin)).strip()
    assert parent == reviewed  # on top: the PR shows the fix as its own commit
    assert pushes == [(BRANCH, False)]
    assert remote_log(origin)[-1] == "KAN-4: review fixes"


def test_make_fix_without_changes_raises(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)
    developer(monkeypatch, nothing)
    with pytest.raises(RuntimeError, match="without changing any files"):
        runner.make_fix(
            pipeline(origin),
            "KAN-4",
            SPEC,
            TWO_SUBTASKS,
            Review.model_validate(CHANGES),
            BRANCH,
            2,
        )
    assert remote_sha(origin) == reviewed


def test_make_fix_problem_commits_nothing(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)
    developer(monkeypatch, lambda root: write("src/a.ts", "half\n")(root) or "can't fix")
    dev, head = runner.make_fix(
        pipeline(origin), "KAN-4", SPEC, TWO_SUBTASKS, Review.model_validate(CHANGES), BRANCH, 2
    )
    assert (dev.problem, head) == ("can't fix", "")
    assert remote_sha(origin) == reviewed


# make_review


def test_make_review_uses_round_two_tier_only_with_previous(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)
    seen: list[dict[str, Any]] = []
    review = Review.model_validate(CHANGES)

    def fake_review(router: Any, spec: Any, plan: Any, ws: Workspace, base: str, **kw: Any) -> Any:
        assert ws.head_sha() == reviewed  # it reviews the agent's branch
        seen.append({"base": base, **kw})
        return review

    monkeypatch.setattr(runner, "review_changes", fake_review)
    args = (pipeline(origin), SPEC, TWO_SUBTASKS, BRANCH, "base-sha", "summary")
    assert runner.make_review(*args, None, 3) is review
    runner.make_review(*args, review, 4)
    assert [s["strong_reason"] for s in seen] == [
        reviewer_tier(TWO_SUBTASKS, 1),
        reviewer_tier(TWO_SUBTASKS, 2),
    ]
    assert seen[1]["strong_reason"].startswith("second review round")
    assert (seen[0]["previous"], seen[1]["previous"]) == (None, review)
    assert seen[0]["base"] == "base-sha" and seen[0]["dev_summary"] == "summary"


# load_design and open_pr

WITH_DESIGN = TicketSpec.model_validate(
    {
        **SPEC.model_dump(),
        "requirements": ["Match https://www.figma.com/design/AbCdEfGhIjKl/Site?node-id=1-2"],
    }
)


def test_ticket_without_design_link_needs_no_figma(tmp_path: Path) -> None:
    assert runner.load_design(pipeline(""), SPEC, tmp_path, Role.PLANNER, lambda k, d: None) is None


def test_load_design_without_figma_client_raises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no Figma token"):
        runner.load_design(pipeline(""), WITH_DESIGN, tmp_path, Role.PLANNER, lambda k, d: None)


def test_load_design_wraps_figma_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(client: Any, link: Any, root: Path) -> Any:
        raise FigmaError("403: no access to the file")

    monkeypatch.setattr(runner, "read_design", refuse)
    figma: Any = object()
    with pytest.raises(RuntimeError, match="couldn't read the Figma design: 403"):
        runner.load_design(
            pipeline("", figma=figma), WITH_DESIGN, tmp_path, Role.PLANNER, lambda k, d: None
        )


def test_open_pr_uses_the_default_branch_as_base() -> None:
    github = FakeGitHub()
    number, url = runner.open_pr(
        pipeline("", github=github, repo="o/r"),
        BRANCH,
        "KAN-4: Contact",
        "body",  # type: ignore[arg-type]
    )
    assert (number, url) == (9, "https://github.com/o/r/pull/9")
    assert github.opened == [
        {"repo": "o/r", "head": BRANCH, "base": "trunk", "title": "KAN-4: Contact", "body": "body"}
    ]


def test_open_pr_needs_github() -> None:
    with pytest.raises(RuntimeError, match="github client"):
        runner.open_pr(pipeline(""), BRANCH, "t", "b")


# make_verify


@contextmanager
def no_agent_run(role: str) -> Iterator[int]:
    yield 7


def verify(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    gates: list[GateResult],
    fixer: Developer | None = None,
    qa: Callable[..., Any] | None = None,
    **kwargs: Any,
) -> Any:
    """make_verify on the reviewed branch with the gate results given in order."""
    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(runner, "run_gate", lambda tools, ws, base: gates.pop(0))
    if fixer is not None:
        monkeypatch.setattr(runner, "develop_ticket", fixer)
    if qa is not None:
        monkeypatch.setattr(runner, "qa_ticket", qa)
    return runner.make_verify(
        pipeline(url, **kwargs),
        "KAN-4",
        SPEC,
        TWO_SUBTASKS,
        BRANCH,
        main_sha(url),
        no_agent_run,
        lambda run_id: lambda kind, data: None,
    )


FAILING = GateResult(passed={"lint": False, "secrets": True}, failures=["lint: 2 errors"])
PASSING = GateResult(passed={"lint": True, "secrets": True}, failures=[])


def fixing(*, calls_check: bool) -> Developer:
    def fixer(router: Any, spec: Any, plan: Any, ws: Workspace, **kwargs: Any) -> DevResult:
        (ws.path / "src/a.ts").write_text("fixed\n")
        if calls_check:
            kwargs["check"]()
        return DevResult(summary="Fixed lint", changed_files=["src/a.ts"])

    return fixer


def test_fixer_finish_runs_the_gate_again(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed_branch(origin)
    final = GateResult(passed={"lint": True, "secrets": True, "todo": True}, failures=[])
    result = verify(origin, monkeypatch, [FAILING, final], fixing(calls_check=True), skip_qa=True)
    assert not result.problem
    assert result.checks == final.passed  # the gate the fixer's finish ran, not made up
    assert result.fixer_summary == "Fixed lint"
    assert remote_log(origin)[-1] == "KAN-4: fix the final checks"
    assert result.head_sha == remote_sha(origin)


def test_fixer_without_check_is_not_all_green(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)
    result = verify(origin, monkeypatch, [FAILING], fixing(calls_check=False), skip_qa=True)
    assert "final checks still fail" in result.problem and "lint: 2 errors" in result.problem
    assert result.checks == FAILING.passed
    assert remote_sha(origin) == reviewed  # nothing pushed


def test_fixer_whose_last_check_failed_is_a_problem(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed_branch(origin)
    result = verify(origin, monkeypatch, [FAILING, FAILING], fixing(calls_check=True), skip_qa=True)
    assert result.problem and result.checks["lint"] is False


def test_fixer_problem_returns_problem_and_no_push(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)

    def gives_up(*_: Any, **__: Any) -> DevResult:
        return DevResult(summary="", changed_files=[], problem="lint rule contradicts the plan")

    result = verify(origin, monkeypatch, [FAILING], gives_up, skip_qa=True)
    assert result.problem == "lint rule contradicts the plan"
    assert remote_sha(origin) == reviewed


def test_skip_qa_pushes_gate_results_only(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    pushes: list[tuple[str, bool]],
) -> None:
    reviewed_branch(origin)
    pushes.clear()
    result = verify(origin, monkeypatch, [PASSING], skip_qa=True)
    assert result.checks == PASSING.passed
    assert (result.qa, result.fixer_summary, result.problem) == (None, "", "")
    assert pushes == [(BRANCH, False)]
    assert result.head_sha == remote_sha(origin)


def test_qa_that_cannot_finish_discards_its_files_and_still_pushes(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewed = reviewed_branch(origin)

    def qa(router: Any, spec: Any, plan: Any, ws: Workspace, **_: Any) -> Any:
        (ws.path / "e2e").mkdir()
        (ws.path / "e2e/half.spec.ts").write_text("test(\n")
        raise AgentLoopError("QA ran out of turns")

    result = verify(origin, monkeypatch, [PASSING], qa=qa)
    assert result.qa is None and not result.problem
    assert remote_sha(origin) == reviewed == result.head_sha  # pushed, without QA's file
    files = git("ls-tree", "-r", "--name-only", BRANCH, cwd=bare(origin)).split()
    assert "e2e/half.spec.ts" not in files


def test_failed_video_upload_keeps_cases_without_links(tmp_path: Path) -> None:
    class BrokenStorage:
        def upload(self, key: str, data: bytes, content_type: str = "") -> None:
            raise ConnectionError("R2 down")

        def download(self, key: str) -> bytes:
            raise AssertionError

    video = tmp_path / "one.webm"
    video.write_bytes(b"webm")
    report: QaReport = qa_report()
    kept = runner.keep_recordings(
        pipeline("", storage=BrokenStorage(), recordings_url="https://api.x/recordings"),
        report,
        [video, None],
    )
    assert [case.video for case in kept.cases] == [case.video for case in report.cases]
    assert len(kept.cases) == len(report.cases)


# run_ticket


def test_approve_plan_without_checkpointer_is_refused() -> None:
    with pytest.raises(ValueError, match="checkpointer"):
        runner.run_ticket(pipeline(""), "KAN-4", approve_plan=True)


def test_pr_url_reaches_the_timeline() -> None:
    shown = runner._what_the_window_shows(
        {"pr_url": "https://github.com/o/r/pull/9", "ticket": {"summary": "Contact"}}
    )
    assert shown == {"pr_url": "https://github.com/o/r/pull/9", "summary": "Contact"}
