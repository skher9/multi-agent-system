"""Diff parsing by hunks, against real git output."""

import subprocess
from pathlib import Path

from agents.diff_parse import parse, path_of
from agents.gate import added_lines
from agents.quality import added_line_numbers
from agents.reviewer import changed_paths


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "core.quotePath=false", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def repo_with_changes(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / "keep.ts").write_text("a\nb\n")
    (repo / "no newline.ts").write_text("x")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "keep.ts").write_text("a\n++ not a header\nb\n")
    (repo / "no newline.ts").write_text("x\ny")
    (repo / "café menu.ts").write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "change")
    return repo, git(repo, "diff", f"{base}..HEAD")


def test_changed_paths_with_space_and_non_ascii(tmp_path: Path) -> None:
    repo, diff = repo_with_changes(tmp_path)
    expected = set(git(repo, "diff", "--name-only", "HEAD~1..HEAD").splitlines())
    assert set(changed_paths(diff)) == expected == {"keep.ts", "no newline.ts", "café menu.ts"}


def test_added_line_starting_with_plus_plus(tmp_path: Path) -> None:
    _, diff = repo_with_changes(tmp_path)
    assert ("keep.ts", "++ not a header") in [(a.path, a.text) for a in added_lines(diff)]
    assert added_line_numbers(diff)["keep.ts"] == {2}


def test_no_newline_marker_keeps_numbers(tmp_path: Path) -> None:
    _, diff = repo_with_changes(tmp_path)
    assert "\\ No newline at end of file" in diff
    # "x" lost its missing newline (a change to line 1) and "y" was added as line 2
    assert added_line_numbers(diff)["no newline.ts"] == {1, 2}


def test_quoted_and_tab_suffixed_paths() -> None:
    assert path_of('"b/caf\\303\\251 \\"menu\\".ts"') == 'café "menu".ts'
    assert path_of("b/with space.ts\t") == "with space.ts"
    assert path_of("/dev/null") == ""


def test_a_deleted_file_has_no_path() -> None:
    diff = "--- a/gone.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
    assert [f.path for f in parse(diff)] == [""]


def test_jwts_are_redacted_from_tool_output() -> None:
    from agents.redact import redact

    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9P"
    assert redact(f"Authorization: Bearer {token}") == "Authorization: Bearer [redacted JWT]"
