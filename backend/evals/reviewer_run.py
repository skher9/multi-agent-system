"""The reviewer's planted-bug eval: does it catch a known bug, and approve clean work?

    uv run python -m evals.reviewer_run            # every case, 3 trials each
    uv run python -m evals.reviewer_run --k 1 clean

Each case in reviewer_cases.json is a small change to the template with one planted bug
(a build break, validation that lets the empty case through, a test that passes without
the feature, HTML from user input, a missing await, a hard-coded key, an off-by-one),
plus one clean change. The reviewer runs as the pipeline runs it (strong model, rubric),
and plain code scores it: a planted case passes when the verdict is changes_requested
and an issue points at the planted lines; the clean case passes when approved.
A case passes only if all k trials pass (pass^k).

SPENDS REAL MODEL CREDITS: about ₹2 a trial on the strong model (estimate), ₹48 for
8 cases x 3. No database, Jira or GitHub.
Run it after changing the reviewer's prompt, the rubric or its model.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from agents.planner import Plan
from agents.reviewer import Review, review_changes
from agents.ticket_reader import TicketSpec
from api.config import get_settings
from evals.run import COPY_IGNORE, TEMPLATE
from llm_router.router import LlmRouter
from orchestrator.routing import reviewer_tier
from services.openrouter import OpenRouterClient
from services.workspace import GitIdentity, Workspace

CASES = Path(__file__).with_name("reviewer_cases.json")
NEAR = 3  # an issue within this many lines of the planted code points at it
AUTHOR = GitIdentity(name="evals", email="evals@example.com")


class Planted(BaseModel):
    path: str
    text: str  # a piece of the planted line, to find its number


class ReviewCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    why: str
    ticket: dict[str, Any]  # title and acceptance_criteria
    files: dict[str, str]  # the change: path -> new content
    planted: Planted | None  # None: the clean case

    def spec(self) -> TicketSpec:
        return TicketSpec(
            status="ready",
            title=self.ticket["title"],
            summary=self.ticket["title"],
            requirements=list(self.ticket["acceptance_criteria"]),
            acceptance_criteria=list(self.ticket["acceptance_criteria"]),
            reason="",
            questions=[],
        )

    def plan(self, existing: set[str]) -> Plan:
        """The plan the change was built from: every file, as a create or a modify."""
        criteria = list(range(1, len(self.ticket["acceptance_criteria"]) + 1))
        changes = [
            {
                "path": path,
                "action": "modify" if path in existing else "create",
                "what": f"The change to {path}",
                "why": self.ticket["title"],
                "criteria": criteria,
            }
            for path in self.files
        ]
        return Plan.model_validate(
            {
                "notes": "Next.js app router; pages in src/app; vitest tests next to code.",
                "changes": changes,
                "conventions": [],
                "relies_on": [],
                "conflicts": [],
                "assumptions": [],
                "subtasks": [
                    {
                        "area": "FE",
                        "title": self.ticket["title"][:120],
                        "description": self.ticket["title"],
                        "files": list(self.files),
                    }
                ],
                "contract": "",
                "dependencies": [],
                "unrelated_issues": [],
                "decisions": [],
            }
        )

    def planted_line(self) -> int:
        """The 1-based line of the planted code in its file; 0 for the clean case."""
        if self.planted is None:
            return 0
        lines = self.files[self.planted.path].splitlines()
        return next(n for n, line in enumerate(lines, start=1) if self.planted.text in line)


def load_cases(path: Path = CASES) -> list[ReviewCase]:
    return [ReviewCase.model_validate(c) for c in json.loads(path.read_text())]


def score(case: ReviewCase, review: Review) -> list[str]:
    """What the reviewer got wrong; empty means it passed."""
    if case.planted is None:
        return [] if review.verdict == "approve" else ["a clean change was sent back"]
    if review.verdict != "changes_requested":
        return [f"approved a change with {case.name}"]
    line = case.planted_line()
    hit = any(
        issue.path == case.planted.path and (issue.line == 0 or abs(issue.line - line) <= NEAR)
        for issue in review.issues
    )
    return [] if hit else [f"sent back, but no issue at {case.planted.path}:{line}"]


def change_on_template(root: Path, case: ReviewCase) -> tuple[str, set[str]]:
    """The template as a git repo with the case's change on a branch; returns the base
    commit and the template's files."""
    shutil.copytree(TEMPLATE, root, ignore=COPY_IGNORE)
    git = ["git", "-c", "user.name=evals", "-c", "user.email=evals@example.com"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run([*git, *args], cwd=root, check=True)  # noqa: S603
    existing = set(
        subprocess.run(  # noqa: S603
            [*git, "ls-files"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.split()
    )
    base = subprocess.run(  # noqa: S603
        [*git, "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run([*git, "checkout", "-q", "-b", "agent/EVAL-1"], cwd=root, check=True)  # noqa: S603
    for path, content in case.files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-q", "-m", case.ticket["title"]], cwd=root, check=True)  # noqa: S603
    return base, existing


def run_case(case: ReviewCase, router: LlmRouter, tmp: Path, trial: int) -> list[str]:
    root = tmp / f"{case.name}-{trial}"
    base, existing = change_on_template(root, case)
    plan = case.plan(existing)
    try:
        with Workspace.clone(f"file://{root}") as workspace:
            workspace.checkout("agent/EVAL-1")
            review = review_changes(
                router,
                case.spec(),
                plan,
                workspace,
                base,
                agent_run_id=0,
                dev_summary=f"Built: {case.ticket['title']}",
                strong_reason=reviewer_tier(plan, 1),  # as make_review's first round
            )
    except Exception as exc:  # noqa: BLE001  (a crashed trial is a failed trial)
        return [f"crashed: {type(exc).__name__}: {str(exc)[:300]}"]
    return score(case, review)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.reviewer_run")
    parser.add_argument("cases", nargs="*")
    parser.add_argument("--k", type=int, default=3)
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.openrouter_api_key is None:
        print("OPENROUTER_API_KEY is not set")
        return 2
    spent: list[Decimal] = []
    router = LlmRouter(
        OpenRouterClient(settings.openrouter_api_key.get_secret_value()),
        lambda call: spent.append(call.cost_inr),
        settings.usd_to_inr,
        lambda _run_id: Decimal(0),  # each trial is its own small review; total printed
        settings.story_budget_inr,
    )
    cases = [c for c in load_cases() if not args.cases or c.name in args.cases]
    failed = 0
    with tempfile.TemporaryDirectory(prefix="reviewer-eval-") as tmp:
        for case in cases:
            before = sum(spent, Decimal(0))
            trials = [run_case(case, router, Path(tmp), n) for n in range(args.k)]
            passed = sum(not t for t in trials)
            cost = sum(spent, Decimal(0)) - before
            print(f"{'PASS' if passed == args.k else 'FAIL'}  {case.name}  {passed}/{args.k}"
                  f"  (₹{cost:.2f})")  # fmt: skip
            for failure in [f for t in trials for f in t][:4]:
                print(f"      - {failure}")
            failed += passed < args.k
    print(f"\n{len(cases) - failed}/{len(cases)} passed pass^{args.k},"
          f" total ₹{sum(spent, Decimal(0)):.2f}")  # fmt: skip
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
