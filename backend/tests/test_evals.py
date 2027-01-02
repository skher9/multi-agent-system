"""Golden tickets: the cases load, and scoring catches each kind of miss (no model calls)."""

import json
from pathlib import Path
from typing import Any

import pytest

from agents.planner import Plan
from agents.ticket_reader import TicketSpec
from evals import record
from evals.run import Case, load_cases, score
from tests.test_planner import GOOD_PLAN
from tests.test_ticket_reader import BLOCKED, READY

CASE = Case(
    name="contact",
    summary="s",
    description="d",
    status="ready",
    conflicts=False,
    creates=["src/app/contact/page.tsx"],
    modifies=["src/app/page.tsx"],
    tests=True,
)


def plan(**changes: Any) -> Plan:
    return Plan.model_validate({**GOOD_PLAN, **changes})


def test_the_golden_cases_load_and_have_unique_names() -> None:
    cases = load_cases()
    assert len(cases) >= 4
    assert len({c.name for c in cases}) == len(cases)
    assert {c.status for c in cases} == {"ready", "blocked"}


def test_a_matching_plan_passes() -> None:
    assert score(CASE, TicketSpec.model_validate(READY), plan()) == []


def test_wrong_reader_status_fails_first() -> None:
    failures = score(CASE, TicketSpec.model_validate(BLOCKED), None)
    assert failures == ["reader said blocked, expected ready"]


def test_missing_files_tests_and_conflicts_are_each_reported() -> None:
    bad = plan(
        changes=[{**GOOD_PLAN["changes"][0], "action": "modify"}],
        conflicts=[{"description": "No backend", "question": "Which?"}],
        subtasks=[],
    )
    failures = score(CASE, TicketSpec.model_validate(READY), bad)
    assert failures == [
        "planner found conflicts (expected conflicts=False)",
        "plan doesn't create src/app/contact/page.tsx",
        "plan doesn't modify src/app/page.tsx",
        "plan has no new or changed test file",
    ]


def test_the_new_rules_each_catch_their_miss() -> None:
    case = CASE.model_copy(
        update={
            "modifies": [],
            "modifies_any": ["src/app/layout.tsx"],
            "never": ["package.json", "e2e/"],
        }
    )
    bad = plan(
        changes=[
            *GOOD_PLAN["changes"],
            {"path": "package.json", "action": "modify", "what": "w", "why": "y", "criteria": [1]},
            {
                "path": "e2e/home.spec.ts",
                "action": "modify",
                "what": "w",
                "why": "y",
                "criteria": [1],
            },
        ]
    )
    assert score(case, TicketSpec.model_validate(READY), bad) == [
        "plan changes none of src/app/layout.tsx",
        "plan touches package.json, which it must not",
        "plan touches e2e/home.spec.ts, which it must not",
    ]


def test_deleting_a_test_is_not_a_test() -> None:
    deleted = [
        GOOD_PLAN["changes"][0],
        {**GOOD_PLAN["changes"][1], "action": "delete"},
        GOOD_PLAN["changes"][2],
    ]
    failures = score(CASE, TicketSpec.model_validate(READY), plan(changes=deleted))
    path = GOOD_PLAN["changes"][1]["path"]
    assert failures == [f"plan deletes the test {path}", "plan has no new or changed test file"]


def test_a_conflict_about_something_else_does_not_pass() -> None:
    case = CASE.model_copy(
        update={"conflicts": True, "conflict_mentions": ["login"], "creates": [], "modifies": []}
    )
    off_topic = [{"description": "No database", "question": "Which one?"}]
    assert score(case, TicketSpec.model_validate(READY), plan(conflicts=off_topic)) == [
        "no conflict mentions 'login'"
    ]
    on_topic = [{"description": "The app has no login", "question": "Add one?"}]
    assert score(case, TicketSpec.model_validate(READY), plan(conflicts=on_topic)) == []


def test_routing_is_scored_without_a_plan() -> None:
    big = TicketSpec.model_validate({**READY, "acceptance_criteria": [f"c{i}" for i in range(6)]})
    case = Case(name="big", summary="s", description="d", status="ready", strong=True)
    assert score(case, big, None) == []
    assert score(case, TicketSpec.model_validate(READY), None) == [
        "routing gave the planner strong=False"
    ]


def test_every_case_is_well_formed() -> None:
    for case in load_cases():
        if case.status == "blocked":
            assert not (case.creates or case.modifies or case.modifies_any or case.tests)
        if case.conflict_mentions:
            assert case.conflicts is True, case.name
        assert case.why, f"{case.name}: say what the case guards against"


def test_eval_record_is_current() -> None:
    """A prompt, schema, skill, model, routing rule or case changed after the last eval
    run: run `uv run python -m evals.run` (paid, about ₹5-25) and commit
    evals/results/latest.json with the change."""
    found = record.load_record()
    assert found is not None, "no eval record: run python -m evals.run"
    assert record.stale_inputs(found) == [], "eval record is stale: run python -m evals.run"
    assert found.k >= 3
    cases = {c.name: c for c in load_cases()}
    assert set(found.cases) == set(cases)
    # Judged by today's labels in cases.json (they aren't part of the fingerprint)
    failed = [n for n, r in found.cases.items() if r.passed < r.trials]
    assert not [n for n in failed if not cases[n].known_failing], "a regression case failed"
    passing = [n for n, r in found.cases.items() if r.passed == r.trials]
    assert not [n for n in passing if cases[n].known_failing], (
        "these known_failing cases passed every trial: drop the mark so they guard regressions"
    )


def test_the_record_round_trips(tmp_path: Path) -> None:
    results = {
        "a": record.CaseResult(passed=3, trials=3),
        "b": record.CaseResult(passed=1, trials=3, known_failing=True),
    }
    written = record.write_record(3, results, "4.20", tmp_path / "latest.json")
    loaded = record.load_record(tmp_path / "latest.json")
    assert loaded is not None
    assert loaded == written and loaded.regressions_passed
    assert record.stale_inputs(loaded) == []
    changed = loaded.model_copy(
        update={"fingerprint": {**loaded.fingerprint, "planner_prompt": "x"}}
    )
    assert record.stale_inputs(changed) == ["planner_prompt"]


def test_every_reviewer_case_builds_and_finds_its_planted_line(tmp_path: Path) -> None:
    from evals.reviewer_run import change_on_template
    from evals.reviewer_run import load_cases as reviewer_cases

    cases = reviewer_cases()
    assert len(cases) == 8 and sum(c.planted is None for c in cases) == 1
    for case in cases:
        root = tmp_path / case.name
        base, existing = change_on_template(root, case)
        assert "src/app/page.tsx" in existing and len(base) == 40
        plan = case.plan(existing)
        assert {c.path for c in plan.changes} == set(case.files)
        assert case.spec().status == "ready"
        if case.planted is not None:
            line = case.planted_line()
            got = (root / case.planted.path).read_text().splitlines()[line - 1]
            assert case.planted.text in got


def test_reviewer_scoring() -> None:
    from agents.reviewer import Issue, Review
    from evals.reviewer_run import load_cases as reviewer_cases
    from evals.reviewer_run import score as review_score

    by_name = {c.name: c for c in reviewer_cases()}
    secret = by_name["hard-coded-secret"]
    line = secret.planted_line()
    checks = [{"criterion": 1, "met": True, "evidence": "route.ts"}]

    def review(verdict: str, *issues: tuple[str, int]) -> Review:
        return Review.model_construct(
            verdict=verdict,
            summary="s",
            issues=[Issue(path=path, problem="p", fix="f", line=n) for path, n in issues],
            criteria_check=checks,
        )

    path = "src/app/api/subscribe/route.ts"
    assert review_score(secret, review("changes_requested", (path, line))) == []
    assert review_score(secret, review("changes_requested", (path, line + 9))) == [
        f"sent back, but no issue at {path}:{line}"
    ]
    assert review_score(secret, review("approve")) == ["approved a change with hard-coded-secret"]
    assert review_score(by_name["clean"], review("approve")) == []
    assert review_score(by_name["clean"], review("changes_requested", (path, 1))) == [
        "a clean change was sent back"
    ]


def test_case_labels_are_not_eval_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Marking a case known_failing (or not) needs no paid run; changing a ticket does."""
    cases = json.loads(record.CASES.read_text())
    before = record.fingerprint()["cases"]
    relabelled = tmp_path / "cases.json"
    relabelled.write_text(json.dumps([{**c, "known_failing": True, "why": "x"} for c in cases]))
    monkeypatch.setattr(record, "CASES", relabelled)
    assert record.fingerprint()["cases"] == before
    relabelled.write_text(json.dumps([{**cases[0], "summary": "changed"}, *cases[1:]]))
    assert record.fingerprint()["cases"] != before
