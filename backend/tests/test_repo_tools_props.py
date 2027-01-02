"""Property tests for the repo path guard, the tool dispatcher and the test-report
summary (F-01, F-32, F-34)."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agents import repo_paths
from agents.repo_tools import TOOL_ARGS, RepoTools, summarise_test_report
from services.workspace import Workspace

PART = st.sampled_from(["..", ".", "a", "b", ".env", ".ENV", ".git", "in_link", "out_link"])


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("guard")
    root = base / "repo"
    (root / "a" / "b").mkdir(parents=True)
    (root / ".git").mkdir()
    (base / "outside").mkdir()
    (base / "outside" / "secret.txt").write_text("CANARY")
    os.symlink(base / "outside", root / "out_link")  # a link out of the repo
    os.symlink(root / "a", root / "in_link")  # a link that stays inside
    return root


@given(st.lists(PART, min_size=1, max_size=6))
def test_resolve_never_escapes(repo: Path, parts: list[str]) -> None:
    rel = "/".join(parts)
    try:
        path = repo_paths.confine(repo, rel)
    except repo_paths.OutsideRepo:
        return
    inside = path.relative_to(repo.resolve()).parts  # raises if outside
    assert not inside or inside[0] != ".git"
    assert not any(p.lower() == ".env" for p in inside)


REPORT_VALUES = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=5)),
    lambda children: st.one_of(
        st.lists(children, max_size=3), st.dictionaries(st.text(max_size=8), children, max_size=3)
    ),
    max_leaves=10,
)


@given(st.dictionaries(st.sampled_from(["numPassedTests", "testResults", "x"]), REPORT_VALUES))
def test_summarise_test_report_never_raises(report: dict[str, Any]) -> None:
    assert isinstance(summarise_test_report(report), str)


# The file tools (run and run_tests start the sandbox: covered by test_repo_tools.py)
FILE_TOOLS = sorted(set(TOOL_ARGS) - {"run", "run_tests"})
ODD_TEXT = st.lists(
    st.sampled_from(["a", "/", ".", "..", "\x00", "\xff", "src", "page.tsx", " ", "*"]), max_size=6
).map("".join)
ARG_VALUES = st.one_of(st.none(), st.integers(), st.booleans(), ODD_TEXT, st.lists(ODD_TEXT))
ARG_NAMES = st.sampled_from(["path", "old", "new", "content", "query", "start", "end", "name"])


@pytest.fixture(scope="module")
def tools(tmp_path_factory: pytest.TempPathFactory) -> RepoTools:
    root = tmp_path_factory.mktemp("tools")
    (root / "src" / "app").mkdir(parents=True)
    (root / "src" / "app" / "page.tsx").write_text("export default function Home() {}\n")
    (root / "bin.dat").write_bytes(b"\xff\xfe\x00")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607
    return RepoTools(Workspace(root, token=None), typecheck_after_edit=False)


@given(
    st.sampled_from(FILE_TOOLS),
    st.one_of(
        st.dictionaries(ARG_NAMES, ARG_VALUES, max_size=4).map(json.dumps),
        ODD_TEXT,  # not JSON at all
    ),
)
def test_repo_tools_call_never_raises(tools: RepoTools, name: str, arguments: str) -> None:
    """A model's tool call, however malformed, comes back as text it can read."""
    assert isinstance(tools.call(name, arguments), str)
