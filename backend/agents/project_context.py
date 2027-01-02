"""The Project Context: what every agent needs to know about the repo before it starts.

Without it, each agent started blank and rediscovered the same things: the planner,
developer and reviewer each read package.json, tsconfig, eslint, vitest, playwright,
next.config, AGENTS.md and README on every ticket (~100 reads in one benchmark round).
Now they are read once, here, and every agent gets them as <project_context>.

Built from the repo's own files, no model call: free, exact, the same for the same
commit. It sits next to the code graph (structure: where things are) and the repo rules
(learned from reviews): together, one shared context.

Files listed in CONTEXT_FILES are answered from here when an agent asks to read them
(see RepoTools), unless the agent changed them in this run.
"""

import json
from pathlib import Path

from agents import repo_paths, skills
from agents.untrusted import attr, block, escape

# Small files that describe the project rather than implement it
CONTEXT_FILES = (
    "AGENTS.md",
    "README.md",
    "package.json",
    "tsconfig.json",
    "next.config.ts",
    "next.config.js",
    "next.config.mjs",
    "eslint.config.mjs",
    "vitest.config.mts",
    "vitest.config.ts",
    "playwright.config.ts",
    "postcss.config.mjs",
    "pnpm-workspace.yaml",
)
MAX_FILE_CHARS = 4000  # one file's share; real config files are far smaller
MAX_TREE_FILES = 300


def context_files(root: Path) -> list[str]:
    """The CONTEXT_FILES this repo has, as repo-relative paths."""
    return [name for name in CONTEXT_FILES if repo_paths.is_file(root, name)]


def project_context(root: Path, tracked_files: list[str], *, has_design: bool = False) -> str:
    """The <project_context> block: stack and scripts, the config files themselves,
    the repo's own instructions, the file tree, and the skills (has_design: the run has
    a Figma design, so its skill is listed)."""
    parts = ["<project_context>", _stack(root)]
    for name in context_files(root):
        if name == "package.json":
            continue  # summarised in the stack above
        try:
            text = repo_paths.read_text(root, name, errors="replace")
        except (repo_paths.OutsideRepo, OSError):
            continue  # changed since context_files() looked
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + f"\n... (cut; read_file {name} for the rest)"
        parts.append(f'<file path="{name}">\n{escape(text.strip())}\n</file>')
    tree = "\n".join(tracked_files[:MAX_TREE_FILES])
    if len(tracked_files) > MAX_TREE_FILES:
        tree += f"\n... ({len(tracked_files) - MAX_TREE_FILES} more; use list_files)"
    parts.append(f"<file_tree>\n{escape(tree)}\n</file_tree>")
    if catalog := skills.catalog(root, has_design=has_design):
        parts.append(catalog)
    parts.append("</project_context>")
    return "\n\n".join(parts)


def _stack(root: Path) -> str:
    """package.json, cut to what agents use: scripts and exact package versions."""
    try:
        text = repo_paths.read_text(root, "package.json", errors="replace")
    except (repo_paths.OutsideRepo, OSError):
        return "<stack>No package.json.</stack>"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return f'<file path="package.json">\n{escape(text[:MAX_FILE_CHARS])}\n</file>'
    lines = [f"Package manager: {data.get('packageManager', 'see lockfile')}"]
    scripts = data.get("scripts") or {}
    if scripts:
        lines.append("Scripts (pnpm <name>):")
        lines += [f"  {name}: {command}" for name, command in scripts.items()]
    for field in ("dependencies", "devDependencies"):
        packages = data.get(field) or {}
        if packages:
            lines.append(f"{field}: " + ", ".join(f"{n}@{v}" for n, v in packages.items()))
    return block("stack", "\n".join(lines))


MAX_HANDOFF_CHARS = 40_000  # all handed-over files together (~10k tokens)


def file_blocks(root: Path, paths: list[str]) -> str:
    """Files' current contents as <file> blocks, for handing work from one agent to the
    next. Paths that aren't text files in the repo are skipped."""
    blocks = [
        f'<file path="{attr(rel)}">\n{escape(text.rstrip())}\n</file>'
        if text is not None
        else f'<file path="{attr(rel)}">(too long to include; read_file it)</file>'
        for rel, text in _handoff(root, paths)
    ]
    return "\n".join(blocks)


def given_in_full(root: Path, paths: list[str]) -> list[str]:
    """The paths file_blocks includes in full: only these may be marked as given
    (RepoTools.mark_given), or the agent can't read the ones that didn't fit."""
    return [rel for rel, text in _handoff(root, paths) if text is not None]


def _handoff(root: Path, paths: list[str]) -> list[tuple[str, str | None]]:
    """(path, text) for each readable text file, in order; text is None once the files
    before it used up MAX_HANDOFF_CHARS."""
    handed: list[tuple[str, str | None]] = []
    used = 0
    for rel in paths:
        try:
            text = repo_paths.read_text(root, rel)
        except (repo_paths.OutsideRepo, OSError, UnicodeDecodeError):
            continue
        if used + len(text) > MAX_HANDOFF_CHARS:
            handed.append((rel, None))
            continue
        used += len(text)
        handed.append((rel, text))
    return handed
