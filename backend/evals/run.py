"""Replay the golden tickets through the ticket reader and planner, and score them.

    uv run python -m evals.run              # every case, 3 trials each, writes the record
    uv run python -m evals.run --k 1        # one trial each (cheaper, no record written)
    uv run python -m evals.run contact-page # one case (no record written)

Uses the real model (costs money: roughly ₹0.1-0.5 per trial) on our Next.js template,
with no database, Jira or GitHub: the ticket text comes from cases.json. The planner is
called as the pipeline calls it (orchestrator/planning.py: routing included). Scoring is
plain code, not a model: did the reader say ready/blocked, did the planner find the
conflict, change the files a human would, leave alone the ones it must not, and plan a
new or changed test? A case passes only if all k trials pass (pass^k): models vary
between calls, and a case that passes 2 of 3 fails users a third of the time.

A full run with k >= 3 writes evals/results/latest.json (evals/record.py); CI fails when
a prompt, skill, model or case changed after it. Cases marked known_failing measure a
capability not reached yet: reported, but they don't fail the run.
Exits 1 if any other case fails.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from agents.code_graph import OUT_FOLDER, CodeGraphFiles, build_graph
from agents.planner import Plan
from agents.repo_tools import TEST_FILE
from agents.ticket_reader import TicketSpec, read_ticket
from api.config import get_settings
from evals.record import CaseResult, write_record
from llm_router.router import LlmRouter
from orchestrator.planning import plan_as_in_production
from orchestrator.routing import planner_tier
from services.jira import JiraTicket
from services.openrouter import OpenRouterClient
from services.workspace import Workspace

CASES = Path(__file__).with_name("cases.json")
TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "nextjs-starter"
COPY_IGNORE = shutil.ignore_patterns("node_modules", ".next", "test-results", "playwright-report")


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    summary: str
    description: str
    status: str  # what the reader must say: "ready" or "blocked"
    conflicts: bool | None = None  # ready tickets: must the planner find conflicts?
    # With conflicts: words one of the conflicts must mention (any case), so a made-up
    # conflict about something else doesn't pass
    conflict_mentions: list[str] = []
    creates: list[str] = []  # files the plan must create
    modifies: list[str] = []  # files the plan must modify
    modifies_any: list[str] = []  # the plan must create or modify at least one of these
    never: list[str] = []  # paths (or folder prefixes ending in /) the plan must not touch
    tests: bool = False  # the plan must create or modify a test file
    strong: bool | None = None  # must routing give the planner the strong model?
    # Files added to the template for this case (path -> content), e.g. the bug to fix
    overlay: dict[str, str] = {}
    known_failing: bool = False  # capability case: reported, doesn't fail the run
    why: str = ""  # what the case guards against, for people reading the results


def load_cases(path: Path = CASES) -> list[Case]:
    return [Case.model_validate(c) for c in json.loads(path.read_text())]


def _touches(path: str, pattern: str) -> bool:
    return path.startswith(pattern) if pattern.endswith("/") else path == pattern


def score(case: Case, spec: TicketSpec, plan: Plan | None) -> list[str]:
    """What the agents got wrong for this case; empty means it passed."""
    if spec.status != case.status:
        return [f"reader said {spec.status}, expected {case.status}"]
    failures = []
    if case.strong is not None and (planner_tier(spec) is not None) != case.strong:
        failures.append(f"routing gave the planner strong={not case.strong}")
    if plan is None:
        return failures
    if case.conflicts is not None and bool(plan.conflicts) != case.conflicts:
        found = "found" if plan.conflicts else "missed"
        failures.append(f"planner {found} conflicts (expected conflicts={case.conflicts})")
    if case.conflict_mentions and plan.conflicts:
        text = " ".join(f"{c.description} {c.question}" for c in plan.conflicts).lower()
        failures += [
            f"no conflict mentions {word!r}"
            for word in case.conflict_mentions
            if word.lower() not in text
        ]
    actions = {(c.action, c.path) for c in plan.changes}
    edited = {c.path for c in plan.changes if c.action in ("create", "modify")}
    failures += [f"plan doesn't create {p}" for p in case.creates if ("create", p) not in actions]
    failures += [f"plan doesn't modify {p}" for p in case.modifies if ("modify", p) not in actions]
    if case.modifies_any and not edited & set(case.modifies_any):
        failures.append(f"plan changes none of {', '.join(case.modifies_any)}")
    failures += [
        f"plan touches {c.path}, which it must not"
        for c in plan.changes
        if any(_touches(c.path, never) for never in case.never)
    ]
    # Deleting a test the repo has hides what it checked (editing one is fine: the
    # template's e2e/home.spec.ts asserts the heading, so a heading change must edit it)
    failures += [
        f"plan deletes the test {c.path}"
        for c in plan.changes
        if c.action == "delete" and TEST_FILE.search(c.path)
    ]
    # A test the plan deletes, or only mentions, proves nothing
    if case.tests and not any(TEST_FILE.search(p) for p in edited):
        failures.append("plan has no new or changed test file")
    return failures


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("cases", nargs="*", help="case names (default: all)")
    parser.add_argument("--k", type=int, default=3, help="trials per case (pass^k)")
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.openrouter_api_key is None:
        print("OPENROUTER_API_KEY is not set")
        return 2
    everything = load_cases()
    cases = [c for c in everything if not args.cases or c.name in args.cases]
    spent: list[Decimal] = []
    trial_start = [Decimal(0)]  # spend when the current trial began
    router = LlmRouter(
        OpenRouterClient(settings.openrouter_api_key.get_secret_value()),
        lambda call: spent.append(call.cost_inr),
        settings.usd_to_inr,
        # Each trial gets the story budget a real run gets, not one budget for the whole
        # eval: a long run must not refuse its last cases' calls
        lambda _run_id: sum(spent, Decimal(0)) - trial_start[0],
        settings.story_budget_inr,
    )
    results: dict[str, CaseResult] = {}
    with tempfile.TemporaryDirectory(prefix="evals-") as tmp:
        repos: dict[str, tuple[Path, CodeGraphFiles]] = {}
        for case in cases:
            key = json.dumps(case.overlay, sort_keys=True)
            if key not in repos:
                repos[key] = _template_repo(Path(tmp) / f"repo-{len(repos)}", case.overlay)
            repo, graph = repos[key]
            before = sum(spent, Decimal(0))
            trials = []
            for _ in range(args.k):
                trial_start[0] = sum(spent, Decimal(0))
                trials.append(_run_case(case, router, repo, graph))
            cost = sum(spent, Decimal(0)) - before
            passed = sum(not failures for failures in trials)
            results[case.name] = CaseResult(
                passed=passed,
                trials=args.k,
                known_failing=case.known_failing,
                failures=[f for failures in trials for f in failures][:6],
                cost_inr=f"{cost:.2f}",
            )
            mark = "PASS" if passed == args.k else ("KNOWN" if case.known_failing else "FAIL")
            print(f"{mark}  {case.name}  {passed}/{args.k}  (₹{cost:.2f})")
            for failure in results[case.name].failures:
                print(f"      - {failure}")
    total = f"{sum(spent, Decimal(0)):.2f}"
    failed = [n for n, r in results.items() if r.passed < r.trials and not r.known_failing]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed pass^{args.k}, total ₹{total}")
    if len(cases) == len(everything) and args.k >= 3:
        write_record(args.k, results, total)
        print("Recorded in evals/results/latest.json: commit it with the change it measured")
    return 1 if failed else 0


def _run_case(case: Case, router: LlmRouter, repo: Path, graph: CodeGraphFiles) -> list[str]:
    ticket = JiraTicket(
        key="EVAL-1",
        issue_type="Story",
        status="To Do",
        summary=case.summary,
        description=case.description,
        labels=[],
    )
    try:
        # agent_run_id 0: no database here, so the id only tags the OpenRouter session
        spec = read_ticket(router, ticket, agent_run_id=0)
        plan = None
        if spec.status == "ready" and case.status == "ready":
            with Workspace.clone(f"file://{repo}") as ws:
                # No project rules: the eval measures the prompts, not one repo's lessons
                plan = plan_as_in_production(router, spec, ws, graph, agent_run_id=0, rules=[])
    except Exception as exc:  # noqa: BLE001  (a crashed case is a failed case; carry on)
        return [f"crashed: {type(exc).__name__}: {str(exc)[:300]}"]
    return score(case, spec, plan)


def _template_repo(repo: Path, overlay: dict[str, str]) -> tuple[Path, CodeGraphFiles]:
    """The template (plus the case's overlay files) as a one-commit git repo, and its
    code graph (agents work on clones of it)."""
    shutil.copytree(TEMPLATE, repo, ignore=COPY_IGNORE)
    for rel, content in overlay.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(content)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "template"]):
        subprocess.run(  # noqa: S603
            ["git", "-c", "user.name=evals", "-c", "user.email=evals@example.com", *args],  # noqa: S607
            cwd=repo,
            check=True,
        )
    graph_dir = repo.with_name(f"{repo.name}-graph")
    graph_dir.mkdir()
    with Workspace.clone(f"file://{repo}") as ws:
        build_graph(ws, graph_dir)
        graph = CodeGraphFiles(graph_dir / OUT_FOLDER, ws.head_sha())
    return repo, graph


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
