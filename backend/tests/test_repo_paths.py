"""Committed or agent-made symlinks must never let host code read or write outside the repo
(audit F-01). Each test plants a canary outside the repo and links to it from inside."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agents import repo_paths
from agents.design import read_design
from agents.grader import _checked_grade
from agents.project_context import file_blocks, project_context
from agents.repo_tools import RepoTools
from agents.reviewer import _checked_review
from services.figma import FigmaError, find_link
from services.workspace import Workspace
from tests.test_figma import URL, fake_figma
from tests.test_grader import GOOD, point
from tests.test_reviewer import APPROVE, scores
from tests.test_workspace import git

CANARY = "CANARY-7f3a"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "secret.txt").write_text(f"DATABASE_URL={CANARY}\n")
    return folder


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "page.tsx").write_text("export const a = 1;\n")
    return root


# --- the helper ----------------------------------------------------------------------


@pytest.mark.parametrize("rel", ["../outside/secret.txt", "/etc/hosts", "a/../../x"])
def test_confine_refuses_paths_out_of_the_repo(repo: Path, rel: str) -> None:
    with pytest.raises(repo_paths.OutsideRepo, match="outside the repo"):
        repo_paths.confine(repo, rel)


def test_links_are_judged_by_where_they_land(repo: Path, outside: Path) -> None:
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("url = https://token@github.com/x/y\n")
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "out").symlink_to(outside / "secret.txt")
    (repo / "git-config").symlink_to(repo / ".git" / "config")
    (repo / "env").symlink_to(repo / ".env")
    (repo / "alias.tsx").symlink_to(repo / "page.tsx")

    for rel, message in [("out", "outside"), ("git-config", ".git"), ("env", ".env")]:
        with pytest.raises(repo_paths.OutsideRepo, match=message):
            repo_paths.read_text(repo, rel)
    assert repo_paths.read_text(repo, "alias.tsx") == "export const a = 1;\n"  # stays inside


def test_only_regular_files_are_read(repo: Path) -> None:
    os.mkfifo(repo / "pipe")  # reading a FIFO with no writer would hang forever
    (repo / "folder").mkdir()
    for rel in ("pipe", "folder"):
        with pytest.raises(repo_paths.OutsideRepo, match="not a regular file"):
            repo_paths.read_text(repo, rel)
    assert not repo_paths.is_file(repo, "pipe")
    with pytest.raises(FileNotFoundError):
        repo_paths.read_text(repo, "missing.txt")


# --- every place that reads the repo -------------------------------------------------


def test_project_context_ignores_links_out_of_the_repo(repo: Path, outside: Path) -> None:
    (repo / "AGENTS.md").symlink_to(outside / "secret.txt")
    (repo / "README.md").symlink_to(outside / "secret.txt")
    (repo / "package.json").symlink_to(outside / "secret.txt")

    context = project_context(repo, ["page.tsx"])
    assert CANARY not in context
    assert "<stack>No package.json.</stack>" in context
    assert CANARY not in file_blocks(repo, ["AGENTS.md", "../outside/secret.txt"])


def test_clone_checks_out_committed_links_as_text(tmp_path: Path, outside: Path) -> None:
    bare = tmp_path / "origin.git"
    git("init", "--quiet", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    seed = tmp_path / "seed"
    git("clone", "--quiet", str(bare), str(seed), cwd=tmp_path)
    (seed / "AGENTS.md").symlink_to(outside / "secret.txt")
    git("add", ".", cwd=seed)
    git("commit", "--quiet", "-m", "link", cwd=seed)
    git("push", "--quiet", "origin", "main", cwd=seed)

    with Workspace.clone(bare.as_uri()) as ws:
        agents_md = ws.path / "AGENTS.md"
        assert not agents_md.is_symlink()
        assert agents_md.read_text() == str(outside / "secret.txt")  # the target, as text


def test_search_and_list_do_not_follow_links_out(repo: Path, outside: Path) -> None:
    (repo / "notes.txt").symlink_to(outside / "secret.txt")
    (repo / "docs").symlink_to(outside, target_is_directory=True)
    tools = RepoTools(Workspace(repo, token=None), typecheck_after_edit=False)

    def call(name: str, **args: object) -> str:
        return tools.call(name, json.dumps(args))

    assert call("search", text=CANARY) == "no matches"
    listing = call("list_files")
    assert "notes.txt" not in listing and "secret.txt" not in listing
    assert call("read_file", path="docs/secret.txt").startswith("ERROR:")


@pytest.mark.parametrize("path", ["../outside/secret.txt", "linked.txt"])
def test_reviewer_quotes_must_come_from_inside_the_repo(
    repo: Path, outside: Path, path: str
) -> None:
    (repo / "linked.txt").symlink_to(outside / "secret.txt")
    issue = {"path": path, "quote": CANARY, "problem": "Leak.", "fix": "None."}
    with pytest.raises(ValidationError, match="can't be read"):
        _checked_review(2, repo).model_validate(
            {**APPROVE, "scores": scores(), "suggestions": [issue]}
        )


def test_grader_quotes_must_come_from_inside_the_repo(repo: Path, outside: Path) -> None:
    (repo / "linked.txt").symlink_to(outside / "secret.txt")
    grade: dict[str, Any] = {**GOOD, "suggestions": [{**point(quote=CANARY), "path": "linked.txt"}]}
    with pytest.raises(ValidationError, match="linked.txt: can't be read"):
        _checked_grade(repo, {"linked.txt"}).model_validate(grade)


def test_design_assets_are_not_written_through_a_link(repo: Path, outside: Path) -> None:
    (repo / "public").mkdir()
    (repo / "public" / "figma").symlink_to(outside, target_is_directory=True)
    before = sorted(p.name for p in outside.iterdir())

    with pytest.raises(FigmaError, match="can't save design assets"):
        read_design(fake_figma([]), find_link(URL), repo)  # type: ignore[arg-type]
    assert sorted(p.name for p in outside.iterdir()) == before
