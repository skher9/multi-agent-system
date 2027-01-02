"""The code behind the published numbers (F-101): the waste classifier, the quality
verdict, and the grade table and its medians. No database, no model calls."""

import json
from typing import Any

from agents.rubric import AREAS
from experiments import hidden
from experiments.grade import aggregate, table
from experiments.report import classify, quality


def call(tool: str, **arguments: str) -> dict[str, Any]:
    return {"tool": tool, "arguments": json.dumps(arguments)}


def test_classify_sorts_every_kind_of_call() -> None:
    calls = [
        call("read_file", path="src/app/about/page.tsx"),
        call("read_file", path="src/app/about/page.tsx"),  # unchanged since: a repeat
        call("edit_file", path="src/app/about/page.tsx"),
        call("read_file", path="src/app/about/page.tsx"),  # changed since: fair
        call("read_file", path="package.json"),
        call("read_file", path="node_modules/next/dist/docs/x.md"),
        call("run", command="cat src/app/page.tsx"),
        call("read_file", path="src/lib/other.ts"),
        call("read_file", path="src/app/layout.tsx"),  # the app's shell: always fair
        call("run", command="pnpm test"),
    ]
    kinds = [kind for _, kind in classify(calls, {"src/app/about/page.tsx"})]
    assert kinds == [
        "useful",
        "repeat read",
        "useful",
        "useful",
        "config read",
        "library",
        "shell read",
        "off-target read",
        "useful",
        "useful",
    ]


def test_classify_reads_arguments_cut_off_mid_json() -> None:
    truncated = [{"tool": "read_file", "arguments": '{"path": "package.json", "start'}]
    assert classify(truncated, set()) == [(truncated[0], "config read")]


WANT = {"outcome": "ready_to_merge", "touch": ["src/app/page.tsx"], "never": ["package.json"]}


def test_quality_is_the_hidden_tests_not_the_reviewer() -> None:
    approved = {"outcome": "ready_to_merge"}
    broken = quality(approved, WANT, {"src/app/page.tsx"}, 0, {"passed": False})
    assert (broken["correct"], broken["reviewer_approved"]) == (False, True)
    # Reviewer sent it to a human, but the hidden tests pass: the code is correct
    works = quality({"outcome": "needs_human"}, WANT, {"src/app/x.tsx"}, 3, {"passed": True})
    assert (works["correct"], works["reviewer_approved"], works["basis"]) == (
        True,
        False,
        "hidden tests",
    )
    touched = quality(approved, WANT, {"src/app/page.tsx", "package.json"}, 0, {"passed": True})
    assert touched["correct"] is False and touched["forbidden_touched"] == ["package.json"]


def test_quality_without_hidden_tests_falls_back_and_says_so() -> None:
    found = quality({"outcome": "ready_to_merge"}, WANT, {"src/app/page.tsx"}, 0, None)
    assert found["correct"] and found["basis"] == "expected files (no hidden tests)"
    missing = quality({"outcome": "ready_to_merge"}, WANT, set(), 0, None)
    assert not missing["correct"] and missing["missing"] == ["src/app/page.tsx"]


def test_a_ticket_that_should_stop_is_scored_on_its_outcome() -> None:
    want = {"outcome": "blocked", "touch": [], "never": []}
    assert quality({"outcome": "blocked"}, want, set(), 0, None)["correct"]
    assert not quality({"outcome": "ready_to_merge"}, want, set(), 0, {"passed": True})["correct"]


def grade(**scores: int) -> dict[str, Any]:
    return {"scores": [{"area": a, "score": scores.get(a, 8)} for a in AREAS]}


def test_aggregate_takes_the_median_and_the_spread() -> None:
    scores, spread = aggregate([grade(tests=6), grade(tests=9), grade(tests=7)])
    assert {s["area"]: s["score"] for s in scores} == {**dict.fromkeys(AREAS, 8), "tests": 7}
    assert spread == {**dict.fromkeys(AREAS, 0), "tests": 3}
    # An even count takes the lower middle: never a half point, never rounded up
    two, _ = aggregate([grade(tests=7), grade(tests=8)])
    assert {s["area"]: s["score"] for s in two}["tests"] == 7


def test_table_marks_the_bar_averages_and_spread() -> None:
    rows = {
        "footer": {"grade": grade()},
        "todo": {"grade": grade(robustness=6), "spread": {a: 1 for a in AREAS}, "grades": [{}] * 3},
        "broken": {"error": "boom"},
    }
    lines = table(rows).splitlines()
    assert lines[1].startswith("footer") and lines[1].endswith("8  ✅")
    assert lines[2].endswith("6  ❌  ±1 over 3")
    assert lines[3] == "broken             error: boom"
    assert lines[4].startswith("average") and "7.0" in lines[4]


def test_every_hidden_spec_belongs_to_a_built_benchmark_ticket() -> None:
    tickets = {t["id"]: t for t in json.loads((hidden.HIDDEN.parent / "tickets.json").read_text())}
    specs = {p.name.removesuffix(".spec.ts") for p in hidden.HIDDEN.glob("*.spec.ts")}
    built = {name for name, t in tickets.items() if t["expect"]["outcome"] == "ready_to_merge"}
    assert specs == built
