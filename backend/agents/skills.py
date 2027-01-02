"""Skills: short, checked know-how an agent loads only when it needs it (progressive
disclosure, as in Anthropic's Agent Skills).

Every agent sees the catalogue (a name and one line each, in <project_context>); the
full text comes from the load_skill tool. In the benchmark, agents read up to ~110
pages of node_modules docs per round because the repo's AGENTS.md tells them to; a skill
gives the few facts a ticket needs, already verified (e.g. next/link needs no mock in
unit tests, which several agents worried about).

A skill is a Markdown file in agents/skills/ with frontmatter: name, description, and
`when`, what makes it relevant:
- `X in package.json`: the repo depends on package X;
- `template X`: the repo is our starter X (package.json "name" is X), for skills that
  describe that repo's own setup;
- `figma`: the run has a Figma design;
- `always` (or none): every repo.
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from agents import repo_paths

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
PACKAGE = re.compile(r"^\"?([@\w./-]+)\"? in package\.json$")
TEMPLATE = re.compile(r"^template ([@\w./-]+)$")
FIGMA = "figma"


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    when: str  # "package X", "template X", "figma", or "" = always
    body: str


def _when(text: str) -> str:
    """The frontmatter's `when` as "package X", "template X", "figma" or "" (always)."""
    text = text.strip()
    if match := PACKAGE.match(text):
        return f"package {match.group(1)}"
    if match := TEMPLATE.match(text):
        return f"template {match.group(1)}"
    if text == FIGMA:
        return FIGMA
    if text in ("", "always"):
        return ""
    raise ValueError(f"unknown skill `when`: {text!r}")


@cache
def all_skills() -> tuple[Skill, ...]:
    skills = []
    for path in sorted(SKILLS_DIR.glob("*.md")):
        text = path.read_text()
        match = FRONTMATTER.match(text)
        if not match:
            continue
        meta = dict(line.split(":", 1) for line in match.group(1).splitlines() if ":" in line)
        skills.append(
            Skill(
                name=meta["name"].strip(),
                description=meta["description"].strip(),
                when=_when(meta.get("when", "")),
                body=text[match.end() :].strip(),
            )
        )
    return tuple(skills)


def _package_json(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(repo_paths.read_text(root, "package.json"))
    except (repo_paths.OutsideRepo, OSError, ValueError):
        return {}  # no readable package.json: only the always-on skills apply
    return data if isinstance(data, dict) else {}


def skills_for(root: Path, *, has_design: bool = False) -> list[Skill]:
    """The skills that apply to this repo (and, for `figma`, this run)."""
    data = _package_json(root)
    met = {f"template {data.get('name')}"} if isinstance(data.get("name"), str) else set()
    for field in ("dependencies", "devDependencies"):
        deps = data.get(field)
        if isinstance(deps, dict):
            met |= {f"package {name}" for name in deps}
    if has_design:
        met.add(FIGMA)
    return [s for s in all_skills() if not s.when or s.when in met]


def catalog(root: Path, *, has_design: bool = False) -> str:
    """The <skills> block for <project_context>: names and one line each. How to use
    them is in the agents' own prompts, not in this data block."""
    skills = skills_for(root, has_design=has_design)
    if not skills:
        return ""
    lines = "\n".join(f"- {s.name}: {s.description}" for s in skills)
    return f"<skills>\n{lines}\n</skills>"


def load(root: Path, name: str, *, has_design: bool = False) -> str:
    available = skills_for(root, has_design=has_design)
    for skill in available:
        if skill.name == name:
            return skill.body
    names = ", ".join(s.name for s in available) or "none"
    raise KeyError(f"no skill {name!r} for this repo; available: {names}")
