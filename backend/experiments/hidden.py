"""Hidden acceptance tests: did each built ticket do what it asked, by a test the agents
never saw?

    cd backend && uv run python -m experiments.hidden <round>          # every built ticket
    uv run python -m experiments.hidden <round> --only footer          # some tickets

The benchmark's old "correct" was the reviewer's own approval plus the expected files
touched: a change that broke the build could pass. Here each ticket in tickets.json has
browser tests written from its acceptance criteria (experiments/hidden/<id>.spec.ts).
They are copied into the agent's branch and run in the local Docker sandbox after a
production build (the template's Playwright config builds and starts the app first), so
a build break fails them too. ₹0: no model calls.

Results: .work/rounds/<round>/hidden.json, which experiments.report scores from.
"""

import argparse
import json
import logging
import shutil
from pathlib import Path
from typing import Any

from agents.repo_tools import E2E_TIMEOUT_SECONDS, RepoTools, clean_output
from experiments.bench import WORK
from services.sandbox import SandboxLimits
from services.workspace import Workspace

HIDDEN = Path(__file__).resolve().parent / "hidden"
TARGET = "e2e/__hidden__"  # inside the Playwright config's testDir
BUILT = ("ready_to_merge", "needs_human", "in_review")

logger = logging.getLogger("hidden")


def spec_for(ticket: str) -> Path | None:
    path = HIDDEN / f"{ticket}.spec.ts"
    return path if path.is_file() else None


def run_hidden(repo_url: str, branch: str, spec: Path) -> dict[str, Any]:
    """Copy the hidden spec into the branch and run only it, in the sandbox."""
    with Workspace.clone(repo_url) as workspace:
        workspace.checkout(branch)
        target = workspace.path / TARGET
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(spec, target / spec.name)
        tools = RepoTools(workspace, typecheck_after_edit=False)
        if error := tools.install():
            return {"passed": False, "exit_code": None, "output": error[-2000:]}
        result = workspace.run(
            ["bash", "-c", f"pnpm exec playwright test {TARGET} --reporter=list"],
            SandboxLimits(timeout_seconds=E2E_TIMEOUT_SECONDS),
        )
    if result.timed_out:
        return {"passed": False, "exit_code": None, "output": "timed out"}
    output = clean_output(result.stdout + result.stderr)
    return {"passed": result.exit_code == 0, "exit_code": result.exit_code, "output": output}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("round")
    parser.add_argument("--only", nargs="*", default=[])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    folder = WORK / "rounds" / args.round
    result = json.loads((folder / "result.json").read_text())
    out = folder / "hidden.json"
    rows: dict[str, Any] = json.loads(out.read_text()) if out.exists() else {}
    for name, run in result["tickets"].items():
        if args.only and name not in args.only:
            continue
        spec = spec_for(name)
        if spec is None or run["outcome"] not in BUILT:
            continue  # blocked or crashed: nothing to test; or no hidden test written
        logger.info("hidden tests: %s (%s)", name, run["key"])
        rows[name] = run_hidden(f"file://{folder / 'repo.git'}", f"agent/{run['key']}", spec)
        logger.info("%s: %s", name, "passed" if rows[name]["passed"] else "FAILED")
        out.write_text(json.dumps(rows, indent=2))  # after every ticket: a stall keeps work
    for name, row in rows.items():
        print(f"{'✅' if row['passed'] else '❌'} {name}")


if __name__ == "__main__":
    main()
