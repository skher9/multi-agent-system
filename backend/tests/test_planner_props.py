"""Property test for plan evidence: only a file git tracks counts (F-36)."""

import posixpath
import subprocess
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agents.planner import _is_tracked_file  # pyright: ignore[reportPrivateUsage]

TRACKED = {"a.ts", "src/b.ts", "src/app/page.tsx"}
PARTS = st.sampled_from(["a.ts", "src", "b.ts", "app", "page.tsx", "c.ts", "..", ".", "x", ""])


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("repo")
    for rel in [*TRACKED, "c.ts", "src/c.ts"]:  # c.ts: on disk, never added
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607
    subprocess.run(["git", "add", *sorted(TRACKED)], cwd=root, check=True)  # noqa: S603, S607
    return root


@given(st.lists(PARTS, min_size=1, max_size=4), st.booleans())
def test_plan_evidence_is_repo_file(repo: Path, parts: list[str], absolute: bool) -> None:
    rel = ("/" if absolute else "") + "/".join(parts)
    accepted = _is_tracked_file(repo, rel, TRACKED)
    # Accepted exactly when the path is relative and names a tracked file inside the repo
    normal = posixpath.normpath(rel)
    assert accepted == (not absolute and normal in TRACKED)
