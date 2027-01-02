"""The eval record: what the last full eval run measured, and what it measured it on.

`python -m evals.run` writes evals/results/latest.json after a full run. It holds the
models the reader and planner used and a hash of everything that steers them: their
prompts and output schemas, the skills, the rubric, the routing rules and the cases.
tests/test_evals.py fails when any of those changed after the record was written, so a
prompt or model change can't merge without a fresh eval run (the run itself costs money
and stays manual; the check is free and runs in CI).
"""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from agents import planner, ticket_reader
from agents.graph_tools import graph_tool_definitions
from agents.repo_tools import READ_ONLY_TOOLS, TOOL_ARGS, definitions
from agents.rubric import RUBRIC
from agents.skills import SKILLS_DIR
from llm_router.models import (
    ESCALATION_MODEL,
    REASONING_EFFORT,
    STRONG_MODEL,
    Role,
    model_for,
)
from orchestrator import routing

EVALS = Path(__file__).resolve().parent
LATEST = EVALS / "results" / "latest.json"
CASES = EVALS / "cases.json"
ROLES = (Role.TICKET_READER, Role.PLANNER)


def _hash(value: Any) -> str:
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str):
        data = value.encode()
    else:
        data = json.dumps(value, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def _files(folder: Path, pattern: str) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(folder.glob(pattern))}


def models() -> dict[str, Any]:
    """The models the eval ran on: each role's standard model and effort, and the
    strong/escalation models routing can switch the planner to."""
    return {
        **{
            role.value: {"model": model_for(role), "effort": REASONING_EFFORT[role]}
            for role in ROLES
        },
        "strong": STRONG_MODEL,
        "escalation": ESCALATION_MODEL,
    }


def fingerprint() -> dict[str, str]:
    """A hash per input that changes what the reader and planner do."""
    planner_tools = [
        *definitions({name: TOOL_ARGS[name] for name in READ_ONLY_TOOLS}),
        *graph_tool_definitions(),
    ]
    return {
        "reader_prompt": _hash(ticket_reader.SYSTEM_PROMPT),
        "reader_schema": _hash(ticket_reader.RESPONSE_FORMAT),
        "planner_prompt": _hash(planner.SYSTEM_PROMPT),
        "planner_schema": _hash(planner.Plan.model_json_schema()),
        "planner_tools": _hash(planner_tools),
        "skills": _hash(_files(SKILLS_DIR, "*.md")),
        "rubric": _hash(RUBRIC.read_bytes()),
        "routing": _hash(
            {
                "big_ticket": routing.BIG_TICKET,
                "big_change": routing.BIG_CHANGE,
                "risky_path": routing.RISKY_PATH.pattern,
            }
        ),
        "models": _hash(models()),
        "cases": _hash(_case_inputs()),
    }


# How a case is judged, not what the agents are given: a label can change (a capability
# case that now passes becomes a regression case) without a new paid run
LABELS = ("known_failing", "why")


def _case_inputs() -> list[dict[str, Any]]:
    cases = json.loads(CASES.read_text())
    return [{k: v for k, v in case.items() if k not in LABELS} for case in cases]


class CaseResult(BaseModel):
    passed: int  # trials that passed
    trials: int
    known_failing: bool = False  # a capability case: reported, doesn't fail the run
    failures: list[str] = []  # from the trials that failed, first few
    cost_inr: str = "0"


class Record(BaseModel):
    ran_at: str
    k: int  # trials per case: pass^k means a case passed all k
    models: dict[str, Any]
    fingerprint: dict[str, str]
    cases: dict[str, CaseResult]
    total_cost_inr: str

    @property
    def regressions_passed(self) -> bool:
        """Every case not marked known_failing passed all its trials."""
        return all(c.passed == c.trials for c in self.cases.values() if not c.known_failing)


def write_record(
    k: int, cases: Mapping[str, CaseResult], total_cost_inr: str, path: Path = LATEST
) -> Record:
    record = Record(
        ran_at=datetime.now(UTC).isoformat(timespec="seconds"),
        k=k,
        models=models(),
        fingerprint=fingerprint(),
        cases=dict(cases),
        total_cost_inr=total_cost_inr,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record.model_dump_json(indent=2) + "\n")
    return record


def load_record(path: Path = LATEST) -> Record | None:
    if not path.is_file():
        return None
    return Record.model_validate_json(path.read_text())


def stale_inputs(record: Record) -> list[str]:
    """The inputs that changed since the record was written."""
    now = fingerprint()
    return sorted(
        name
        for name in now.keys() | record.fingerprint.keys()
        if now.get(name) != record.fingerprint.get(name)
    )
