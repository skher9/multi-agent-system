"""The gate's scans, the fixer mode, the QA agent and the verify box, without a sandbox."""

import json
from pathlib import Path
from typing import Any

import pytest

from agents.developer import develop_ticket
from agents.gate import added_lines, run_gate, scan
from agents.planner import Plan
from agents.qa import qa_markdown, qa_ticket
from agents.quality import QualityFindings
from agents.repo_tools import RepoTools
from services.workspace import Workspace
from tests.test_agent_loop import Script, call, reply
from tests.test_developer import fake_checks  # noqa: F401  (fixture)
from tests.test_planner import GOOD_PLAN, SPEC
from tests.test_workspace import git, origin  # noqa: F401  (origin is a fixture)

PLAN = Plan.model_validate(GOOD_PLAN)

DIFF = """\
diff --git a/src/app/page.tsx b/src/app/page.tsx
--- a/src/app/page.tsx
+++ b/src/app/page.tsx
@@ -1,3 +1,3 @@
-export default function Home() { return <main>Hi</main> }
+// ... rest of the code unchanged
+const key = "sk-or-v1-abcdefghijklmnopqrstuvwxyz123456"
 export const x = 1
diff --git a/old.ts b/old.ts
--- a/old.ts
+++ /dev/null
@@ -1 +0,0 @@
-gone
"""


def test_added_lines_know_their_file_and_skip_deletions() -> None:
    lines = added_lines(DIFF)
    assert [(line.path, line.text) for line in lines] == [
        ("src/app/page.tsx", "// ... rest of the code unchanged"),
        ("src/app/page.tsx", 'const key = "sk-or-v1-abcdefghijklmnopqrstuvwxyz123456"'),
    ]


def test_scan_finds_placeholders_and_secrets_without_repeating_the_secret() -> None:
    found = scan(added_lines(DIFF))
    assert found["placeholders"] == ["src/app/page.tsx: // ... rest of the code unchanged"]
    assert found["secrets"] == ["src/app/page.tsx: looks like a API key (sk-...)"]
    assert "abcdefghij" not in json.dumps(found)


@pytest.mark.parametrize(
    "line",
    [
        "// TODO: implement validation",
        "{/* existing code here */}",
        "-----BEGIN RSA PRIVATE KEY-----",
        "token = 'ghp_" + "a" * 36 + "'",
        "AKIAABCDEFGHIJKLMNOP",
    ],
)
def test_scan_catches(line: str) -> None:
    found = scan(added_lines(one_line_diff("a.ts", line)))
    assert found["placeholders"] or found["secrets"]


def one_line_diff(path: str, line: str) -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n"


@pytest.mark.parametrize(
    "line", ["const rest = items.slice(1)", "// the form keeps the existing value", "skip-link"]
)
def test_scan_leaves_ordinary_code_alone(line: str) -> None:
    found = scan(added_lines(one_line_diff("a.ts", line)))
    assert found == {"placeholders": [], "secrets": [], "shortcuts": []}


JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"


@pytest.mark.parametrize(
    "line",
    [
        'it.skip("renders", () => {})',
        'test.only("renders", () => {})',
        'describe.only("page", () => {})',
        'it.todo("later")',
        'xit("renders", () => {})',
        "// @ts-ignore",
        "// eslint-disable-next-line no-console",
        "} catch (error) {}",
        "} catch {}",
    ],
)
def test_gate_fails_on_new_skip_or_only(line: str) -> None:
    """Skipping a test or silencing a check isn't fixing the code [F-38, F-115]."""
    assert scan(added_lines(one_line_diff("a.test.ts", line)))["shortcuts"]


def test_gate_fails_on_unplanned_test_deletion(
    origin: str,  # noqa: F811
    fake_checks: list[list[str]],  # noqa: F811
) -> None:
    with Workspace.clone(origin) as ws:
        (ws.path / "a.test.ts").write_text("test('x', () => {})\n")
        (ws.path / "old.test.ts").write_text("test('y', () => {})\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "tests", cwd=ws.path)
        base = ws.head_sha()
        (ws.path / "a.test.ts").unlink()
        (ws.path / "old.test.ts").unlink()
        result = run_gate(RepoTools(ws), ws, base, {"old.test.ts"})
    assert result.passed["deleted tests"] is False
    assert result.failures[-1].endswith(
        "doesn't delete (fix the code or the test instead):\na.test.ts"
    )


@pytest.mark.parametrize(
    "line",
    [
        f'const token = "{JWT}"',
        'const db = "postgresql://app:s3cr3tPassw0rd@ep-cool-1.aws.neon.tech/app"',
        'const password = "hunter2hunter2"',
        "API_KEY: 'a1b2c3d4e5f6g7h8'",
    ],
)
def test_scan_catches_jwts_connection_strings_and_passwords(line: str) -> None:
    found = scan(added_lines(one_line_diff("src/db.ts", line)))
    assert found["secrets"]
    assert "s3cr3t" not in json.dumps(found) and "hunter2" not in json.dumps(found)


@pytest.mark.parametrize(
    "line",
    [
        'const url = "postgresql://app:pw@localhost:5432/app"',
        "const url = `postgres://${user}:${password}@${host}/db`",
        "const password = process.env.DB_PASSWORD",
        'const password = "your-password-here"',
    ],
)
def test_scan_leaves_local_urls_and_env_reads_alone(line: str) -> None:
    assert not scan(added_lines(one_line_diff("src/db.ts", line)))["secrets"]


def test_example_passwords_in_tests_are_not_secrets() -> None:
    line = 'await page.fill("#password", "correct-horse-battery")'
    diff = one_line_diff("e2e/login.spec.ts", f'const password = "correct-horse"; {line}')
    assert not scan(added_lines(diff))["secrets"]
    assert scan(added_lines(one_line_diff("e2e/login.spec.ts", f'"{JWT}"')))["secrets"]


def test_run_gate_reports_each_check_and_scan(
    origin: str,  # noqa: F811
    fake_checks: list[list[str]],  # noqa: F811
) -> None:
    fake_checks.append(["lint failed (exit code 1):\nunused variable"])
    with Workspace.clone(origin) as ws:
        base = ws.head_sha()
        (ws.path / "a.ts").write_text("// TODO: implement\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "x", cwd=ws.path)
        result = run_gate(RepoTools(ws), ws, base, set())
    assert result.passed == {
        "lint": False,
        "typecheck": True,
        "unit tests": True,
        "placeholders": False,
        "secrets": True,
        "shortcuts": True,
        "deleted tests": True,
    }
    assert not result.ok
    assert result.failures[1].startswith("placeholders found in added lines:\na.ts:")


def test_the_gate_builds_the_app_when_the_repo_has_a_build_script(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agents import quality
    from services.sandbox import SandboxResult

    commands: list[str] = []

    def fake_run(self: Workspace, command: list[str], limits: Any = None) -> SandboxResult:
        commands.append(command[-1])
        failed = command[-1] == "pnpm build"
        return SandboxResult(1 if failed else 0, "Route segment config", "", timed_out=False)

    monkeypatch.setattr(Workspace, "run", fake_run)
    monkeypatch.setattr(quality, "run_scanners", lambda workspace, files: None)
    with Workspace.clone(origin) as ws:
        base = ws.head_sha()
        no_script = run_gate(RepoTools(ws), ws, base, set())
        (ws.path / "package.json").write_text('{"scripts": {"build": "next build"}}')
        result = run_gate(RepoTools(ws), ws, base, set())
    assert "build" not in no_script.passed and no_script.ok
    assert commands[-4:] == ["pnpm lint", "pnpm typecheck", "pnpm test", "pnpm build"]
    assert result.passed["build"] is False and result.passed["lint"] is True
    assert result.failures == ["build failed (exit code 1):\nRoute segment config"]


def test_the_fixer_gets_only_the_failures_and_must_pass_the_gate(
    origin: str,  # noqa: F811
    fake_checks: list[list[str]],  # noqa: F811
) -> None:
    gate_runs: list[list[str]] = [["secrets found in added lines:\na.ts: looks like a key"], []]
    script = Script(
        reply(call("create_file", {"path": "src/fix.ts", "content": "ok\n"})),
        reply(call("finish", {"summary": "Moved the key to an env var"})),  # gate still fails
        reply(call("finish", {"summary": "Moved the key to an env var"})),
    )
    with Workspace.clone(origin) as ws:
        result = develop_ticket(
            script.router(),
            SPEC,
            PLAN,
            ws,
            agent_run_id=1,
            failures=["lint failed (exit code 1):\nunused variable"],
            check=lambda: gate_runs.pop(0),
        )
    assert result.summary == "Moved the key to an env var"
    task = script.sent[0]["messages"][1]["content"]
    assert (
        "<check_failures>\nlint failed (exit code 1):\nunused variable\n</check_failures>" in task
    )
    assert "Your subtask: [" not in task  # not a build: no subtask
    rejected = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"][1]
    assert "secrets found" in rejected


CASES = {
    "cases": [
        {
            "criterion": 1,
            "title": "The contact page shows the form",
            "steps": ["Open /contact"],
            "expected": "A form with name, email and message",
        },
        {
            "criterion": 2,
            "title": "Sending the form thanks the user",
            "steps": ["Open /contact", "Fill the form", "Click Send"],
            "expected": "A thank-you message",
        },
    ]
}
QA_DONE = {"summary": "One test per case", "bugs": []}
TEST_FILE = {"path": "e2e/contact.spec.ts", "content": "test()\n"}


def report(folder: Path, failed: tuple[str, ...] = (), skip: tuple[str, ...] = ()) -> None:
    """Write Playwright's JSON report for CASES into the recordings folder, with a video
    per test."""
    specs = []
    for case in CASES["cases"]:
        title = case["title"]
        if title in skip:
            continue
        video = folder / "results" / f"{len(specs)}" / "video.webm"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"webm")
        inside = f"/mas-recordings/{video.relative_to(folder)}"
        result = {
            "status": "failed" if title in failed else "passed",
            "duration": 1500,
            "errors": [{"message": "expected thanks"}] if title in failed else [],
            "attachments": [{"name": "video", "path": inside}],
        }
        specs.append(
            {
                "title": title,
                "file": "contact.spec.ts",
                "ok": title not in failed,
                "tests": [{"results": [result]}],
            }
        )
    (folder / "report.json").write_text(json.dumps({"suites": [{"specs": specs}]}))


class CheckQueue(list[list[str]]):
    """Failures for the next check runs (empty: pass), and which checks each run asked for."""

    checked: list[tuple[str, ...]]


@pytest.fixture
def qa_checks(monkeypatch: pytest.MonkeyPatch) -> CheckQueue:
    """Fake lint and typecheck at QA's finish: append failures; default passes."""
    queue = CheckQueue()
    queue.checked = []

    def run_checks(
        self: RepoTools, *, build: bool = False, only: tuple[str, ...] = ()
    ) -> list[str]:
        queue.checked.append(only)
        return queue.pop(0) if queue else []

    monkeypatch.setattr(RepoTools, "run_checks", run_checks)
    return queue


@pytest.fixture
def e2e(monkeypatch: pytest.MonkeyPatch, qa_checks: CheckQueue) -> list[tuple[int, str]]:
    """Fake browser test runs: append (exit code, output); default passes."""
    runs: list[tuple[int, str]] = []
    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(
        RepoTools, "run_e2e", lambda self, record_to=None: runs.pop(0) if runs else (0, "2 passed")
    )
    return runs


def test_qa_writes_only_e2e_tests_and_they_must_pass(
    origin: str,  # noqa: F811
    e2e: list[tuple[int, str]],
) -> None:
    e2e.append((1, "1 failed: thanks you"))  # the run at its first real finish
    script = Script(
        reply(call("create_file", {"path": "src/app/page.tsx", "content": "hack"})),
        reply(call("finish", QA_DONE)),  # no cases yet
        reply(call("plan_cases", {"cases": CASES["cases"][:1]})),  # misses criterion 2
        reply(call("plan_cases", CASES)),
        reply(call("create_file", TEST_FILE)),
        reply(call("finish", QA_DONE)),  # tests fail, no bugs listed
        reply(call("finish", QA_DONE)),
    )
    events: list[dict[str, Any]] = []
    with Workspace.clone(origin) as ws:
        result, files, videos = qa_ticket(
            script.router(),
            SPEC,
            PLAN,
            ws,
            agent_run_id=1,
            rules=["Find elements by role (a reviewer asked)"],
            on_event=lambda _kind, data: events.append(data),
        )
        assert not (ws.path / "src/app/page.tsx").exists()
    # QA sees the repo and its reviewers' rules, like the other agents [P4-3]
    task = script.sent[0]["messages"][1]["content"]
    assert task.startswith("<project_context>") and "<ticket>" in task
    assert task.endswith("<repo_rules>\n- Find elements by role (a reviewer asked)\n</repo_rules>")
    assert files == ["e2e/contact.spec.ts"]
    # No Playwright report: the exit code alone proves nothing per case [F-40]
    assert [case.passed for case in result.cases] == [None, None]
    table = qa_markdown(result, SPEC.acceptance_criteria)
    assert "0 passed, 2 not verified." in table and "| ⚠️ not verified |" in table
    assert videos == [None, None]  # nothing was recorded here
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert results[0].startswith("ERROR: you can only change files in e2e/")
    assert "save the test cases with plan_cases first" in results[1]
    assert "every criterion (1 to 2) needs at least one case" in results[2]
    assert results[3].startswith("2 test cases saved")
    assert "the browser tests failed" in results[5] and "1 failed: thanks you" in results[5]
    assert any("Planned 2 test cases" in str(e.get("text")) for e in events)
    assert script.sent[0]["model"] == "deepseek/deepseek-v4.1-flash"


def test_qa_reuses_a_browser_run_until_a_test_file_changes(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    qa_checks: CheckQueue,
) -> None:
    runs: list[int] = []
    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(
        RepoTools, "run_e2e", lambda self, record_to=None: (runs.append(1), (0, "2 passed"))[1]
    )
    spec = "e2e/contact.spec.ts"
    script = Script(
        reply(call("plan_cases", CASES)),
        reply(call("create_file", {"path": spec, "content": "test()\n"})),
        reply(call("run_e2e", {})),  # run 1
        reply(call("run_e2e", {})),  # nothing changed: reused
        reply(call("edit_file", {"path": spec, "old_text": "test()", "new_text": "test(1)"})),
        reply(call("run_e2e", {})),  # run 2
        reply(call("finish", QA_DONE)),  # nothing changed since run 2: reused
    )
    with Workspace.clone(origin) as ws:
        qa_ticket(script.router(), SPEC, PLAN, ws, agent_run_id=1)
    assert len(runs) == 2
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert results[2] == "exit code 0\n2 passed"
    assert results[3].startswith("(no test file changed since the last run: same result)")


def test_qa_results_come_from_the_report_not_the_agent(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    qa_checks: CheckQueue,
) -> None:
    thanks = CASES["cases"][1]["title"]
    # Run 1: the second case has no test. Run 2: it fails. The agent says nothing failed
    runs: list[dict[str, Any]] = [{"skip": (thanks,)}, {"failed": (thanks,)}, {"failed": (thanks,)}]

    def fake_run(self: RepoTools, record_to: Path | None = None) -> tuple[int, str]:
        assert record_to == tmp_path
        run = runs.pop(0)
        report(tmp_path, **run)
        return (1, "1 failed") if run.get("failed") else (0, "1 passed")

    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(RepoTools, "run_e2e", fake_run)
    bug = {"criterion": 2, "problem": "Send does nothing", "test": thanks}
    script = Script(
        reply(call("plan_cases", CASES)),
        reply(call("create_file", TEST_FILE)),
        reply(call("finish", QA_DONE)),  # a case without a test
        reply(
            call("edit_file", {"path": TEST_FILE["path"], "old_text": "test()", "new_text": "t(2)"})
        ),
        reply(call("finish", {**QA_DONE, "bugs": [{**bug, "criterion": 1}]})),  # wrong criterion
        reply(call("finish", {**QA_DONE, "bugs": [bug]})),
    )
    with Workspace.clone(origin) as ws:
        result, _files, videos = qa_ticket(
            script.router(), SPEC, PLAN, ws, agent_run_id=1, record_to=tmp_path
        )
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert "have no browser test with exactly their title" in results[2] and thanks in results[2]
    assert "the tests for criterion [2] fail and no bug explains them" in results[4]
    assert [case.passed for case in result.cases] == [True, False]
    assert result.cases[1].error == "expected thanks" and result.cases[1].seconds == 1.5
    assert [video is not None and video.read_bytes() == b"webm" for video in videos] == [True, True]

    linked = result.model_copy(
        update={
            "cases": [c.model_copy(update={"video": "https://x/t/1.webm"}) for c in result.cases]
        }
    )
    table = qa_markdown(linked, SPEC.acceptance_criteria)
    assert "2 test cases run in a real browser: 1 passed, 1 failed. Each one was recorded" in table
    assert f"| 2 | {thanks} | 2 | ❌ | [▶ Watch (2s)](https://x/t/1.webm) |" in table
    assert "Criterion 2: Submitting thanks you" in table and "3. Click Send" in table
    assert f"- Criterion 2: Send does nothing (`{thanks}`)" in table


def test_qa_finish_refuses_skip_or_only_in_e2e_files(
    origin: str,  # noqa: F811
    e2e: list[tuple[int, str]],
) -> None:
    """A skipped test showed ✅ for a criterion nothing checked [F-06]."""
    skip = {"path": "e2e/contact.spec.ts", "content": 'test.skip("shows the form", () => {})\n'}
    script = Script(
        reply(call("plan_cases", CASES)),
        reply(call("create_file", skip)),
        reply(call("finish", QA_DONE)),
        reply(
            call("edit_file", {"path": skip["path"], "old_text": "test.skip", "new_text": "test"})
        ),
        reply(call("finish", QA_DONE)),
    )
    with Workspace.clone(origin) as ws:
        qa_ticket(script.router(), SPEC, PLAN, ws, agent_run_id=1)
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert "remove test.skip" in results[2] and "e2e/contact.spec.ts" in results[2]


def test_qa_tests_must_pass_lint_and_typecheck(
    origin: str,  # noqa: F811
    e2e: list[tuple[int, str]],
    qa_checks: CheckQueue,
) -> None:
    """QA's tests come after the gate: lint failing on them would fail the PR's CI."""
    qa_checks.append(["lint failed (exit code 1):\ne2e/contact.spec.ts: no-unused-vars"])
    script = Script(
        reply(call("plan_cases", CASES)),
        reply(call("create_file", TEST_FILE)),
        reply(call("finish", QA_DONE)),  # lint fails
        reply(call("finish", QA_DONE)),
    )
    with Workspace.clone(origin) as ws:
        qa_ticket(script.router(), SPEC, PLAN, ws, agent_run_id=1)
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert "must pass lint and typecheck" in results[-1] and "no-unused-vars" in results[-1]
    assert qa_checks.checked == [("lint", "typecheck")] * 2


def test_duplicate_and_skipped_titles_are_rejected(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    qa_checks: CheckQueue,
) -> None:
    first = CASES["cases"][0]["title"]
    runs = ["duplicate", "skipped", "ok"]

    def fake_run(self: RepoTools, record_to: Path | None = None) -> tuple[int, str]:
        report(tmp_path)
        data = json.loads((tmp_path / "report.json").read_text())
        specs = data["suites"][0]["specs"]
        run = runs.pop(0)
        if run == "duplicate":
            specs.append({**specs[0]})
        elif run == "skipped":
            specs[0]["tests"][0]["results"][0]["status"] = "skipped"
        (tmp_path / "report.json").write_text(json.dumps(data))
        return 0, "ok"

    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(RepoTools, "run_e2e", fake_run)
    edit = {"path": TEST_FILE["path"], "old_text": "test()", "new_text": "test(1)"}
    script = Script(
        reply(call("plan_cases", CASES)),
        reply(call("create_file", TEST_FILE)),
        reply(call("finish", QA_DONE)),
        reply(call("edit_file", edit)),
        reply(call("finish", QA_DONE)),
        reply(call("edit_file", {**edit, "old_text": "test(1)", "new_text": "test(2)"})),
        reply(call("finish", QA_DONE)),
    )
    with Workspace.clone(origin) as ws:
        result, _files, _videos = qa_ticket(
            script.router(), SPEC, PLAN, ws, agent_run_id=1, record_to=tmp_path
        )
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert "share a title" in results[2] and first in results[2]
    assert "were skipped" in results[4] and first in results[4]
    assert [case.passed for case in result.cases] == [True, True]


def test_qa_write_tool_with_broken_arguments_is_an_error(
    origin: str,  # noqa: F811
    e2e: list[tuple[int, str]],
) -> None:
    """Cut-off arguments used to raise out of QA and sink a built branch [F-07]."""
    broken = {
        "id": "b",
        "type": "function",
        "function": {"name": "create_file", "arguments": '{"pa'},
    }
    listed = {"id": "l", "type": "function", "function": {"name": "edit_file", "arguments": "[1]"}}
    script = Script(
        reply(broken),
        reply(listed),
        reply(call("plan_cases", CASES)),
        reply(call("create_file", TEST_FILE)),
        reply(call("finish", QA_DONE)),
    )
    with Workspace.clone(origin) as ws:
        qa_ticket(script.router(), SPEC, PLAN, ws, agent_run_id=1)
    results = [m["content"] for m in script.sent[-1]["messages"] if m["role"] == "tool"]
    assert results[0].startswith("ERROR: bad arguments for create_file")
    assert results[1].startswith("ERROR: you can only change files in e2e/")


def qa_report() -> Any:
    from agents.qa import QaReport

    cases = [{**case, "passed": True} for case in CASES["cases"]]
    return QaReport.model_validate({"summary": "One test per case", "cases": cases})


def test_make_verify_fixes_then_tests_then_pushes(
    origin: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    from agents.developer import DevResult
    from agents.gate import GateResult
    from orchestrator import runner

    with Workspace.clone(origin) as ws:
        base = ws.head_sha()
        ws.create_branch("agent/KAN-4")
        (ws.path / "a.ts").write_text("x\n")
        git("add", ".", cwd=ws.path)
        git("commit", "--quiet", "-m", "dev", cwd=ws.path)
        ws.push("agent/KAN-4")

    gates = [
        GateResult(passed={"lint": False, "secrets": True}, failures=["lint failed"]),
        GateResult(passed={"lint": True, "secrets": True}, failures=[]),  # the fixer's finish
    ]
    monkeypatch.setattr(RepoTools, "install", lambda self: "")
    monkeypatch.setattr(runner, "run_gate", lambda tools, ws, base, deletions: gates.pop(0))
    monkeypatch.setattr(runner, "project_rules", lambda factory, project_id: [])  # no database
    notes = QualityFindings(ran=True, notes=["e2e/contact.spec.ts:1-6 repeats itself"])
    monkeypatch.setattr(runner, "scan_code", lambda ws, diff: notes)

    def fake_fixer(*args: Any, **kwargs: Any) -> DevResult:
        assert kwargs["failures"] == ["lint failed"]
        (args[3].path / "a.ts").write_text("fixed\n")
        assert kwargs["check"]() == []  # finish runs the whole gate again
        return DevResult(summary="Fixed lint", changed_files=["a.ts"])

    def fake_qa(router: Any, spec: Any, plan: Any, ws: Workspace, **_: Any) -> Any:
        (ws.path / "e2e").mkdir()
        (ws.path / "e2e/contact.spec.ts").write_text("test()\n")
        videos = [ws.path.parent / "one.webm", None]
        videos[0].write_bytes(b"webm")  # type: ignore[union-attr]
        return qa_report(), ["e2e/contact.spec.ts"], videos

    monkeypatch.setattr(runner, "develop_ticket", fake_fixer)
    monkeypatch.setattr(runner, "qa_ticket", fake_qa)
    roles: list[str] = []

    @contextmanager
    def start_agent(role: str) -> Any:
        roles.append(role)
        yield len(roles)

    uploads: dict[str, bytes] = {}
    seen: list[dict[str, Any]] = []

    class Store:
        def upload(self, key: str, data: bytes, content_type: str = "") -> None:
            assert content_type == "video/webm"
            uploads[key] = data

        def download(self, key: str) -> bytes:
            return uploads[key]

    pipeline = runner.Pipeline(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        1,
        repo_url=origin,
        storage=Store(),
        recordings_url="https://api.test/recordings/",
    )
    result = runner.make_verify(
        pipeline,
        "KAN-4",
        SPEC,
        PLAN,
        "agent/KAN-4",
        base,
        start_agent,
        lambda _id: lambda k, d: seen.append(d),
    )

    assert roles == ["fixer", "qa"]
    assert result.checks == {"lint": True, "secrets": True}
    assert result.fixer_summary == "Fixed lint"
    assert result.notes == ["e2e/contact.spec.ts:1-6 repeats itself"]  # scanned after QA
    assert result.qa is not None and not result.problem
    (key,) = uploads  # one video uploaded, behind a long random token
    assert key.startswith("recordings/") and key.endswith("/1.webm") and len(key) > 40
    links = [case.video for case in result.qa.cases]
    assert links == [f"https://api.test/{key}", ""]
    # The run page gets every case, with its result and video, as one event
    (shown,) = [d for d in seen if "tests" in d]
    assert shown["text"] == "Tested 2 cases in the browser: 2 passed"
    assert [t["video"] for t in shown["tests"]] == links
    assert shown["tests"][1]["steps"] == ["Open /contact", "Fill the form", "Click Send"]
    remote = Path(origin.removeprefix("file://"))
    log = git("log", "--format=%s", "agent/KAN-4", cwd=remote)
    assert log.splitlines()[:2] == ["KAN-4: browser tests", "KAN-4: fix the final checks"]
    assert result.head_sha == git("rev-parse", "agent/KAN-4", cwd=remote).strip()
