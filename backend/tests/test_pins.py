"""Tool versions pinned in more than one place must agree (F-152).

The sandbox image (Docker, local) and its E2B twin (cloud) install the same tools as the
template agents copy and as CI; a bump in one place and not the others breaks runs only
on the host that drifted.
"""

import json
import re
from pathlib import Path

from agents.code_graph import GRAPHIFY_VERSION

REPO = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (REPO / path).read_text()


def found(pattern: str, path: str) -> set[str]:
    """Every version the pattern captures in the file; at least one must be there."""
    versions = set(re.findall(pattern, read(path)))
    assert versions, f"no {pattern!r} in {path}: update this test if the pin moved"
    return versions


def package_manager(path: str) -> str:
    return json.loads(read(path))["packageManager"].removeprefix("pnpm@")


def test_playwright_versions_agree() -> None:
    template = json.loads(read("templates/nextjs-starter/package.json"))
    npm = template["devDependencies"]["@playwright/test"]
    image = r"mcr\.microsoft\.com/playwright:v([\d.]+)-noble"
    assert found(image, "sandbox/Dockerfile") == {npm}
    assert found(image, "backend/services/sandbox_e2b.py") == {npm}


def test_pnpm_versions_agree() -> None:
    manifests = [
        "package.json",
        "web/package.json",
        "templates/nextjs-starter/package.json",
        "sandbox/quality/package.json",
    ]
    versions = {package_manager(path) for path in manifests}
    installed = r"npm install -g pnpm@([\d.]+)"
    versions |= found(installed, "sandbox/Dockerfile")
    versions |= found(installed, "backend/services/sandbox_e2b.py")
    assert len(versions) == 1, versions


def test_uv_versions_agree() -> None:
    versions = found(r"ghcr\.io/astral-sh/uv:([\d.]+)", "sandbox/Dockerfile")
    versions |= found(r"ghcr\.io/astral-sh/uv:([\d.]+)", "backend/Dockerfile")
    versions |= found(r"astral\.sh/uv/([\d.]+)/install\.sh", "backend/services/sandbox_e2b.py")
    setup_uv = r'setup-uv@[^\n]*\n\s*with:\n\s*version: "([\d.]+)"'
    versions |= found(setup_uv, ".github/workflows/ci.yml")
    assert len(versions) == 1, versions


def test_graphify_versions_agree() -> None:
    pin = r"graphifyy==([\d.]+)"
    assert found(pin, "sandbox/Dockerfile") == {GRAPHIFY_VERSION}
    assert found(pin, "backend/services/sandbox_e2b.py") == {GRAPHIFY_VERSION}
