"""Repo tools on a temp folder. Tests marked `docker` run real sandbox commands."""

import json
import shutil
from pathlib import Path

import pytest

from agents.repo_tools import (
    MAX_OUTPUT_LINES,
    RepoTools,
    clean_output,
    summarise_test_report,
    tool_definitions,
)
from services.workspace import Workspace
from tests.test_sandbox import docker

TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "nextjs-starter"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "app").mkdir(parents=True)
    (root / "src" / "app" / "page.tsx").write_text(
        "export default function Home() {\n  return <h1>Hi</h1>;\n}\n"
    )
    (root / "README.md").write_text("# Demo\n")
    (root / ".env").write_text("SECRET=1\n")
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "index.js").write_text("Hi\n")
    return root


@pytest.fixture
def tools(repo: Path) -> RepoTools:
    return RepoTools(Workspace(repo, token=None), typecheck_after_edit=False)


def call(tools: RepoTools, name: str, **args: object) -> str:
    return tools.call(name, json.dumps(args))


def test_definitions_cover_every_tool_with_a_schema() -> None:
    defs = {d["function"]["name"]: d["function"] for d in tool_definitions()}
    assert set(defs) == {
        "list_files", "search", "read_file", "edit_file", "create_file", "delete_file",
        "run", "run_tests", "load_skill",
    }  # fmt: skip
    edit = defs["edit_file"]
    assert "exactly once" in edit["description"]
    assert edit["parameters"]["required"] == ["path", "old_text", "new_text"]
    assert edit["parameters"]["additionalProperties"] is False


def test_list_files_skips_generated_folders(tools: RepoTools) -> None:
    listing = call(tools, "list_files").splitlines()
    assert "src/app/page.tsx" in listing
    assert "README.md" in listing
    assert not any(line.startswith("node_modules") for line in listing)


def test_search_finds_text_with_line_numbers(tools: RepoTools) -> None:
    assert call(tools, "search", text="<h1>") == "src/app/page.tsx:2: return <h1>Hi</h1>;"
    assert call(tools, "search", text="nowhere") == "no matches"


def test_read_file_shows_line_numbers_and_ranges(tools: RepoTools) -> None:
    out = call(tools, "read_file", path="src/app/page.tsx", start_line=2, end_line=2)
    assert out == "    2    return <h1>Hi</h1>;\n(lines 2-2 of 3)"


def test_edit_file_replaces_unique_text_and_tracks_changes(tools: RepoTools, repo: Path) -> None:
    out = call(tools, "edit_file", path="src/app/page.tsx", old_text="Hi", new_text="Hello")
    assert out == "Edited src/app/page.tsx."
    assert "<h1>Hello</h1>" in (repo / "src/app/page.tsx").read_text()
    assert tools.changed_files == {"src/app/page.tsx"}


def test_edit_file_refuses_ambiguous_or_missing_text(tools: RepoTools, repo: Path) -> None:
    (repo / "twice.txt").write_text("a\na\n")
    assert "appears 2 times" in call(
        tools, "edit_file", path="twice.txt", old_text="a", new_text="b"
    )
    assert "appears 0 times" in call(
        tools, "edit_file", path="twice.txt", old_text="z", new_text="b"
    )
    assert tools.changed_files == set()


def test_create_file_makes_folders_but_never_overwrites(tools: RepoTools, repo: Path) -> None:
    out = call(tools, "create_file", path="src/app/contact/page.tsx", content="x")
    assert out == "Created src/app/contact/page.tsx."
    assert (repo / "src/app/contact/page.tsx").read_text() == "x"
    assert "already exists" in call(tools, "create_file", path="README.md", content="y")


@pytest.mark.parametrize(
    "path", ["../outside.txt", "/etc/passwd", "src/../../x", ".git/config", ".env"]
)
def test_paths_outside_repo_git_and_secrets_are_refused(tools: RepoTools, path: str) -> None:
    out = call(tools, "read_file", path=path)
    assert out.startswith("ERROR:")


def test_symlink_pointing_outside_the_repo_is_refused(
    tools: RepoTools, repo: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    (repo / "sneaky").symlink_to(secret)
    assert call(tools, "read_file", path="sneaky") == "ERROR: 'sneaky' is outside the repo"


def test_bad_calls_come_back_as_error_text(tools: RepoTools) -> None:
    assert tools.call("delete_everything", "{}").startswith("ERROR: unknown tool")
    assert tools.call("read_file", "not json").startswith("ERROR: bad arguments")
    assert tools.call("read_file", json.dumps({"path": "a", "extra": 1})).startswith(
        "ERROR: bad arguments"
    )


def test_clean_output_strips_colours_and_keeps_the_tail() -> None:
    text = "\x1b[32mok\x1b[0m\n" + "\n".join(f"line {i}" for i in range(200))
    lines = clean_output(text).splitlines()
    assert lines[0].startswith("... (")
    assert lines[-1] == "line 199"
    assert len(lines) == MAX_OUTPUT_LINES + 1
    assert clean_output("\x1b[31mred\x1b[0m") == "red"


def test_test_report_becomes_a_short_list() -> None:
    report = {
        "numPassedTests": 1,
        "numFailedTests": 1,
        "numTotalTests": 2,
        "testResults": [
            {
                "name": "/workspace/a.test.tsx",
                "status": "failed",
                "message": "",
                "assertionResults": [
                    {"fullName": "shows heading", "status": "passed", "failureMessages": []},
                    {
                        "fullName": "shows form",
                        "status": "failed",
                        "failureMessages": ["expected 1 to be 2"],
                    },
                ],
            },
            {
                "name": "/workspace/b.test.tsx",
                "status": "failed",
                "message": "SyntaxError",
                "assertionResults": [],
            },
        ],
    }
    assert summarise_test_report(report) == (
        "1 passed, 1 failed (of 2)\n"
        "PASS  shows heading\n"
        "FAILED  shows form\n"
        "      expected 1 to be 2\n"
        "FAILED TO LOAD  /workspace/b.test.tsx\n"
        "      SyntaxError"
    )


@docker
def test_real_sandbox_run_tests_and_typecheck_after_edit(tmp_path: Path) -> None:
    root = tmp_path / "app"
    shutil.copytree(TEMPLATE, root, ignore=shutil.ignore_patterns("node_modules", ".next"))
    tools = RepoTools(Workspace(root, token=None))
    assert call(tools, "run", command="pnpm install --offline --frozen-lockfile").startswith(
        "exit code 0"
    )

    assert call(tools, "run_tests").startswith("1 passed, 0 failed")

    broken = call(tools, "create_file", path="src/bad.ts", content="const n: number = 'text';\n")
    assert "Type-check FAILED" in broken
    assert "src/bad.ts" in broken


def test_delete_file_removes_it_and_records_the_change(tools: RepoTools, repo: Path) -> None:
    (repo / "old.ts").write_text("x")
    assert call(tools, "delete_file", path="old.ts") == "Deleted old.ts."
    assert not (repo / "old.ts").exists()
    assert tools.changed_files == {"old.ts"}
    assert call(tools, "delete_file", path="old.ts").startswith("ERROR")
    assert call(tools, "delete_file", path="../outside.ts").startswith("ERROR")


def test_listing_inside_node_modules_directly_works(tools: RepoTools) -> None:
    tools._installed = True  # this fixture's node_modules is already on disk
    assert tools.call("list_files", '{"path": "node_modules/pkg"}') == "node_modules/pkg/index.js"
    # From the root, node_modules is still skipped
    assert "node_modules" not in tools.call("list_files", '{"path": "."}')


def test_with_e2b_node_modules_is_read_in_the_sandbox(
    tools: RepoTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import sandbox_e2b

    sent: list[str] = []

    def fake_sandbox(command: str, timeout_seconds: int = 60, label: str = "") -> tuple[int, str]:
        sent.append(command)
        return 0, "    1  docs here"

    monkeypatch.setattr(sandbox_e2b, "enabled", lambda: True)
    monkeypatch.setattr(tools, "_sandbox", fake_sandbox)
    out = tools.call("read_file", '{"path": "node_modules/next/dist/docs/x.md", "start_line": 1}')
    assert out == "    1  docs here"
    assert sent[0].startswith("pnpm install")  # installed on first look, not up front
    assert "node_modules/next/dist/docs/x.md" in sent[1]
    tools.call("search", '{"text": "a; rm -rf /", "path": "node_modules"}')
    assert "'a; rm -rf /'" in sent[2]  # quoted, never run as shell
    # Normal repo files still come from the host, and nothing installs twice
    assert "Hi" in tools.call("read_file", '{"path": "src/app/page.tsx"}')
    assert len(sent) == 3


def test_packages_install_only_when_node_modules_is_opened(
    tools: RepoTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    installs: list[str] = []
    monkeypatch.setattr(
        tools, "_sandbox", lambda c, timeout_seconds=0, label="": installs.append(c) or (0, "")
    )
    tools.call("read_file", '{"path": "src/app/page.tsx"}')
    tools.call("list_files", '{"path": "src"}')
    assert installs == []
    tools.call("list_files", '{"path": "node_modules/pkg"}')
    tools.call("read_file", '{"path": "node_modules/pkg/index.js"}')
    assert installs == ["pnpm install --frozen-lockfile --prefer-offline"]


def test_a_second_install_is_skipped_until_the_lockfile_changes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.sandbox import SandboxResult

    workspace = Workspace(repo, token=None)
    commands: list[str] = []
    monkeypatch.setattr(
        Workspace,
        "run",
        lambda self, command, limits=None: (
            commands.append(command[-1]) or SandboxResult(0, "", "", timed_out=False)
        ),
    )
    (repo / "package.json").write_text("{}")
    (repo / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n")
    first = RepoTools(workspace)
    assert first.install() == ""
    assert RepoTools(workspace).install() == ""  # e.g. the next subtask, or QA after the gate
    assert len(commands) == 1
    (repo / "pnpm-lock.yaml").write_text("lockfileVersion: 9\nnew: package\n")
    assert RepoTools(workspace).install() == ""
    assert len(commands) == 2
    assert first.time_summary().startswith("Sandbox time: install ")
    assert RepoTools(workspace).time_summary() == ""


def test_search_and_list_never_show_secrets_files(tools: RepoTools, repo: Path) -> None:
    (repo / ".ENV.local").write_text("SECRET=1\n")
    (repo / ".npmrc").write_text("//registry.npmjs.org/:_authToken=SECRET\n")
    (repo / "certs").mkdir()
    (repo / "certs" / "server.PEM").write_text("SECRET\n")
    assert call(tools, "search", text="SECRET") == "no matches"
    listing = call(tools, "list_files")
    assert (
        ".env" not in listing.lower() and ".npmrc" not in listing and ".pem" not in listing.lower()
    )
    for path in (".ENV.local", ".Env", ".npmrc", "certs/server.PEM"):
        assert call(tools, "read_file", path=path).startswith("ERROR: secret files")
    assert call(tools, "search", text="").startswith("ERROR: bad arguments")


def test_tool_output_has_tokens_redacted(tools: RepoTools, repo: Path) -> None:
    key = "sk-or-v1-" + "a" * 40
    (repo / "config.ts").write_text(
        f'const key = "{key}";\nconst db = "postgresql://app:hunter2@db.example/app";\n'
    )
    out = call(tools, "read_file", path="config.ts")
    assert key not in out and "[redacted API key (sk-...)]" in out
    assert "hunter2" not in out and "postgresql://app:[redacted]@db.example/app" in out
    assert key not in call(tools, "search", text="const")


def test_read_past_line_400_is_allowed(tools: RepoTools, repo: Path) -> None:
    """A default read shows lines 1-400: the rest must stay readable [F-08]."""
    (repo / "big.ts").write_text("".join(f"line {n}\n" for n in range(1, 901)))
    assert "(lines 1-400 of 900)" in call(tools, "read_file", path="big.ts")
    rest = call(tools, "read_file", path="big.ts", start_line=401)
    assert "line 401" in rest and "(lines 401-800 of 900)" in rest


def test_read_guard_only_refuses_ranges_already_shown(tools: RepoTools, repo: Path) -> None:
    (repo / "big.ts").write_text("".join(f"line {n}\n" for n in range(1, 901)))
    call(tools, "read_file", path="big.ts")
    assert "unchanged since" in call(tools, "read_file", path="big.ts", start_line=10, end_line=20)
    assert "line 850" in call(tools, "read_file", path="big.ts", start_line=801)
    # Not contiguous from line 1: lines 401-800 are still readable
    assert "line 401" in call(tools, "read_file", path="big.ts", start_line=401)
    assert "unchanged since" in call(tools, "read_file", path="big.ts", start_line=401)
    (repo / "big.ts").write_text("changed\n")
    assert "changed" in call(tools, "read_file", path="big.ts")


def test_mark_given_only_marks_included_files(tools: RepoTools, repo: Path) -> None:
    """A file too big for the handoff isn't "given in full": reading it works [F-09]."""
    from agents.project_context import MAX_HANDOFF_CHARS, file_blocks, given_in_full

    (repo / "huge.ts").write_text("x" * (MAX_HANDOFF_CHARS + 1))
    paths = ["src/app/page.tsx", "huge.ts"]
    assert "(too long to include" in file_blocks(repo, paths)
    assert given_in_full(repo, paths) == ["src/app/page.tsx"]
    tools.mark_given(given_in_full(repo, paths))
    assert "given to you in full" in call(tools, "read_file", path="src/app/page.tsx")
    assert "xxxx" in call(tools, "read_file", path="huge.ts")


def test_forget_reads_allows_a_re_read(tools: RepoTools) -> None:
    call(tools, "read_file", path="src/app/page.tsx")
    assert "unchanged since" in call(tools, "read_file", path="src/app/page.tsx")
    tools.forget_reads(["./src/app/page.tsx"])
    assert "Home" in call(tools, "read_file", path="src/app/page.tsx")


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("read_file", {"path": "src/\x00x.ts"}),
        ("edit_file", {"path": "bin.dat", "old_text": "a", "new_text": "b"}),
        ("create_file", {"path": "README.md/inner.ts", "content": "x"}),
        ("list_files", {"path": "src/\x00"}),
    ],
)
def test_odd_calls_are_errors_never_crashes(
    tools: RepoTools, repo: Path, name: str, args: dict[str, str]
) -> None:
    """One odd tool call must not fail the whole develop or fix step [F-34]."""
    (repo / "bin.dat").write_bytes(b"\xff\xfe\x00a")
    assert call(tools, name, **args).startswith("ERROR")


def test_run_tests_with_a_truncated_report_is_an_error_not_a_crash(
    tools: RepoTools, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_sandbox(command: str, timeout_seconds: int = 0, label: str = "") -> tuple[int, str]:
        (repo / ".mas-vitest.json").write_text('{"numPassedTests": 1, "testRes')
        return 1, "raw output"

    from agents import repo_tools

    monkeypatch.setattr(repo_tools, "TEST_REPORT", ".mas-vitest.json")
    monkeypatch.setattr(tools, "_sandbox", fake_sandbox)
    assert "incomplete" in call(tools, "run_tests") and "raw output" in call(tools, "run_tests")


@pytest.mark.parametrize(
    "report",
    [
        {},
        [],
        {"testResults": [{"assertionResults": [{"status": "failed"}]}]},
        {"testResults": [{"status": "failed", "assertionResults": []}]},
        {"testResults": ["x", {"assertionResults": "nope"}]},
    ],
)
def test_summarise_test_report_never_raises(report: object) -> None:
    assert isinstance(summarise_test_report(report), str)


def test_install_runs_again_after_sandbox_timeout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2B throws the box (and node_modules) away on a timeout [F-42]."""
    from services import sandbox_e2b
    from services.sandbox import SandboxResult

    workspace = Workspace(repo, token=None)
    commands: list[str] = []

    def run(self: Workspace, command: list[str], limits: object = None) -> SandboxResult:
        commands.append(command[-1])
        return SandboxResult(0, "", "", timed_out="e2e" in command[-1])

    monkeypatch.setattr(Workspace, "run", run)
    monkeypatch.setattr(sandbox_e2b, "enabled", lambda: True)
    (repo / "package.json").write_text("{}")
    tools = RepoTools(workspace)
    assert tools.install() == ""
    assert tools.run_e2e()[0] == -1
    assert tools.install() == ""
    assert commands.count("pnpm install --frozen-lockfile --prefer-offline") == 2
