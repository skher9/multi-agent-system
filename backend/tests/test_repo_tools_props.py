"""Property tests for the repo path guard and the test-report summary (F-01, F-32, F-34)."""

import os
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agents import repo_paths
from agents.repo_tools import summarise_test_report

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


@pytest.mark.xfail(strict=True, reason="P1-13 (F-34): a truncated vitest report crashes")
@given(st.dictionaries(st.sampled_from(["numPassedTests", "testResults", "x"]), REPORT_VALUES))
def test_summarise_test_report_never_raises(report: dict[str, Any]) -> None:
    assert isinstance(summarise_test_report(report), str)
