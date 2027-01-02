"""The gate: plain-code checks on the whole branch before a PR opens. No model calls.

Each subtask already passed lint, typecheck and the unit tests on its own; the gate runs
them once more on the finished branch (a later subtask can break an earlier one), builds
the app, and adds scans of the lines the agents added:

- placeholders: code swapped for "// ... rest of the code" or "TODO: implement", which
  models sometimes write instead of the real thing, silently deleting what was there.
- secrets: API keys or private keys pasted into code.
- code smells and duplication (agents/quality.py): SonarSource's rules and a copied-code
  finder, stricter than most repos' own lint.

Code checks, agents fix and judge: a failure here goes to the fixer agent.
"""

import re
from dataclasses import dataclass

from pydantic import BaseModel

from agents.diff_parse import parse
from agents.qa import QaReport
from agents.quality import scan_code
from agents.redact import SECRETS
from agents.repo_tools import BUILD_CHECK, CHECKS, TEST_FILE, RepoTools
from services.workspace import Workspace

PLACEHOLDERS = re.compile(
    r"(rest|remainder) of (the )?(code|file|implementation|component)"
    r"|(existing|previous|other) code (here|unchanged|remains|goes)"
    r"|\.\.\.\s*(existing|unchanged|same as before)"
    r"|todo:?\s*implement"
    r"|(implementation|your code) (goes )?here",
    re.IGNORECASE,
)
# Ways to make checks pass without the work: skipping or only-running tests, silencing
# the type checker or the linter, swallowing errors
SHORTCUTS = re.compile(
    r"\b(?:it|test|describe)(?:\.describe)?\.(?:skip|only|todo)\b"
    r"|\bx(?:it|describe|test)\("
    r"|@ts-(?:ignore|nocheck)"
    r"|eslint-disable"
    r"|catch\s*(?:\([^)]*\))?\s*\{\s*\}"
)
SCANS = ("placeholders", "secrets", "shortcuts")

# Secrets only the gate looks for, outside test files: tests and fixtures are full of
# example passwords and local database URLs, and those aren't leaks.
GATE_SECRETS = {
    "connection string with a password": re.compile(
        r"\b[a-z][a-z0-9+.-]*://[^:/@\s'\"]+:(?![$<{]|password@|pass@|secret@)[^@\s'\"]+@"
        r"(?!localhost|127\.|0\.0\.0\.0|\[::1\]|host\.docker\.internal)[a-z0-9.-]+",
        re.IGNORECASE,
    ),
    "hard-coded password or secret": re.compile(
        r"\b(password|passwd|secret|api_?key|access_?token|auth_?token|client_?secret)"
        r"[\"']?\s*[:=]\s*[\"'](?![$<{]|your|example|changeme|xxx)[^\"'\s]{8,}[\"']",
        re.IGNORECASE,
    ),
}
# Where made-up passwords are normal (test logins, fixtures, examples): GATE_SECRETS skip
# these. Wider than repo_tools.TEST_FILE, which finds the test files themselves.
SAMPLE_FILE = re.compile(
    r"(^|/)(tests?|__tests__|e2e|fixtures?|mocks?|__mocks__)/|\.(test|spec|e2e)\.|\.example$"
)


@dataclass(frozen=True)
class AddedLine:
    path: str
    text: str


@dataclass(frozen=True)
class GateResult:
    passed: dict[str, bool]  # each check and scan by name -> passed?
    failures: list[str]  # what failed, with output, for the fixer
    notes: tuple[str, ...] = ()  # small things that don't fail the gate, for the reviewer

    @property
    def ok(self) -> bool:
        return not self.failures


class VerifyResult(BaseModel):
    """What the verify box found: the gate, the fixer's work if it ran, the QA report."""

    checks: dict[str, bool]  # the final gate, each check and scan by name
    fixer_summary: str = ""  # empty: the gate passed first time
    qa: QaReport | None = None  # None: QA couldn't finish (the PR says so)
    head_sha: str = ""
    notes: list[str] = []  # the gate's notes for the reviewer (small repeats)
    problem: str = ""  # non-empty: the gate still fails, a human needs to look


def added_lines(diff: str) -> list[AddedLine]:
    """The lines a unified diff adds, with the file each is in."""
    return [AddedLine(f.path, text) for f in parse(diff) if f.path for _, text in f.added]


def scan(added: list[AddedLine]) -> dict[str, list[str]]:
    """Placeholder and secret findings in added lines, by scan name. A secret's value is
    never repeated in a finding, only where it is and what kind."""
    found: dict[str, list[str]] = {name: [] for name in SCANS}
    for line in added:
        if PLACEHOLDERS.search(line.text):
            found["placeholders"].append(f"{line.path}: {line.text.strip()[:160]}")
        patterns = SECRETS if SAMPLE_FILE.search(line.path) else SECRETS | GATE_SECRETS
        for kind, pattern in patterns.items():
            if pattern.search(line.text):
                found["secrets"].append(f"{line.path}: looks like a {kind}")
        if SHORTCUTS.search(line.text):
            found["shortcuts"].append(f"{line.path}: {line.text.strip()[:160]}")
    return found


def deleted_paths(diff: str) -> list[str]:
    """The files a unified diff deletes."""
    deleted, old = [], ""
    for line in diff.splitlines():
        if line.startswith("--- "):
            old = line.removeprefix("--- ").removeprefix("a/")
        elif line == "+++ /dev/null" and old != "/dev/null":
            deleted.append(old)
    return deleted


def run_gate(
    tools: RepoTools, workspace: Workspace, base_sha: str, planned_deletions: set[str]
) -> GateResult:
    """Every check and scan on the branch since base_sha (the planned commit), counting
    work not committed yet: the fixer's finish runs this before its commit.
    planned_deletions: files the plan deletes; deleting any other test fails the gate
    (deleting a failing test is not fixing it)."""
    check_failures = tools.run_checks(build=True)
    names = [*CHECKS, *([BUILD_CHECK[0]] if tools.has_build_script() else [])]
    passed = {
        name: not any(f.startswith(f"{name} failed") for f in check_failures) for name in names
    }
    failures = list(check_failures)
    diff = workspace.diff(base_sha, uncommitted=True)
    found = scan(added_lines(diff))
    quality = scan_code(workspace, diff)
    if quality.ran:
        found |= {"code smells": quality.smells, "duplication": quality.duplication}
    for name, findings in found.items():
        passed[name] = not findings
        if findings:
            failures.append(f"{name} found in added lines:\n" + "\n".join(findings))
    deleted = [
        path
        for path in deleted_paths(diff)
        if TEST_FILE.search(path) and path not in planned_deletions
    ]
    passed["deleted tests"] = not deleted
    if deleted:
        failures.append(
            "tests deleted that the plan doesn't delete (fix the code or the test instead):\n"
            + "\n".join(deleted)
        )
    return GateResult(passed=passed, failures=failures, notes=tuple(quality.notes))
