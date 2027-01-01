"""Property tests for the diff parsers the gate, scanners and reviewer rely on (F-91).

Checked against real git and difflib: a path or line they misread is a file the
reviewer can't quote or a secret the scan never sees.
"""

import difflib
import subprocess
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agents.gate import added_lines
from agents.quality import added_line_numbers
from agents.reviewer import changed_paths

LINES = st.lists(
    st.text(alphabet=st.sampled_from("ab+- "), min_size=0, max_size=6), min_size=0, max_size=8
)


def unified(old: list[str], new: list[str]) -> str:
    return "".join(
        difflib.unified_diff(
            [f"{line}\n" for line in old],
            [f"{line}\n" for line in new],
            fromfile="a/x.ts",
            tofile="b/x.ts",
        )
    )


def difflib_added(old: list[str], new: list[str]) -> list[str]:
    body = unified(old, new).splitlines()[2:]  # past the ---/+++ header
    return [line[1:] for line in body if line.startswith("+")]


def plain_lines(draw_from: list[str]) -> bool:
    return not any(line.startswith("++") for line in draw_from)


@given(LINES.filter(plain_lines), LINES.filter(plain_lines))
def test_added_lines_match_difflib(old: list[str], new: list[str]) -> None:
    found = added_lines(unified(old, new))
    assert [line.text for line in found] == difflib_added(old, new)
    assert all(line.path == "x.ts" for line in found)


@pytest.mark.xfail(strict=True, reason="P2-16 (F-91): an added '++ x' line reads as a header")
@given(LINES, LINES.map(lambda lines: [*lines, "++ x"]))
def test_added_lines_starting_with_plus_plus(old: list[str], new: list[str]) -> None:
    assert [line.text for line in added_lines(unified(old, new))] == difflib_added(old, new)


@given(LINES.filter(plain_lines), LINES.filter(plain_lines))
def test_added_line_numbers_match_file(old: list[str], new: list[str]) -> None:
    numbers = added_line_numbers(unified(old, new)).get("x.ts", set())
    added = difflib_added(old, new)
    assert len(numbers) == len(added)
    assert sorted(new[n - 1] for n in numbers) == sorted(added)


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


NAME = st.text(alphabet=st.sampled_from("abc_-"), min_size=1, max_size=6)


def changed_paths_match_git(tmp: Path, names: list[str]) -> None:
    repo = tmp / f"r{abs(hash(tuple(names)))}"
    repo.mkdir()
    git("init", "--quiet", "-b", "main", cwd=repo)
    (repo / "base.txt").write_text("base\n")
    git("add", ".", cwd=repo)
    git("commit", "--quiet", "-m", "base", cwd=repo)
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("new\n")
    git("add", ".", cwd=repo)
    diff = git("diff", "--cached", cwd=repo)
    expected = git("diff", "--cached", "--name-only", "-z", cwd=repo).split("\0")
    assert set(changed_paths(diff)) == {p for p in expected if p}


@settings(max_examples=15)
@given(
    st.lists(st.builds(lambda a, b: f"{a}/{b}.ts", NAME, NAME), min_size=1, max_size=3, unique=True)
)
def test_changed_paths_roundtrip(
    tmp_path_factory: pytest.TempPathFactory, names: list[str]
) -> None:
    changed_paths_match_git(tmp_path_factory.mktemp("diff"), names)


@pytest.mark.xfail(strict=True, reason="P2-16 (F-91): git quotes paths with spaces/non-ASCII")
@settings(max_examples=5)
@given(st.lists(st.sampled_from(["my file.ts", "café.ts", "a b/c.ts"]), min_size=1, unique=True))
def test_changed_paths_with_space_and_non_ascii(
    tmp_path_factory: pytest.TempPathFactory, names: list[str]
) -> None:
    changed_paths_match_git(tmp_path_factory.mktemp("diff"), names)
