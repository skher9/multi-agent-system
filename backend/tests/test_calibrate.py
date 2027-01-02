"""Comparing a person's rubric scores with the grader's. No model calls."""

import json
from pathlib import Path

import pytest

from agents.rubric import AREAS
from experiments.calibrate import compare, grader_scores, report, template


def grades(tmp_path: Path, **tickets: int) -> None:
    """A round "r1" whose tickets each got one score in every area."""
    rows = {
        name: {"grade": {"scores": [{"area": a, "score": score} for a in AREAS]}}
        for name, score in tickets.items()
    }
    rows["crashed"] = {"error": "boom"}  # type: ignore[dict-item]
    folder = tmp_path / "rounds" / "r1"
    folder.mkdir(parents=True)
    (folder / "grades.json").write_text(json.dumps(rows))


def test_template_lists_graded_tickets_and_keeps_scores_already_given(tmp_path: Path) -> None:
    grades(tmp_path, footer=8, todo=6)
    mine = {"r1/footer": {"tests": 7}, "old/ticket": {"tests": 5}}
    form = template(tmp_path, ["r1"], mine)  # type: ignore[arg-type]
    assert set(form) == {"r1/footer", "r1/todo", "old/ticket"}  # the crashed one isn't there
    assert form["r1/footer"] == {**dict.fromkeys(AREAS), "tests": 7}
    assert form["r1/todo"] == dict.fromkeys(AREAS)


def test_compare_measures_the_gap_per_area_and_skips_blanks(tmp_path: Path) -> None:
    grades(tmp_path, footer=8, todo=6)
    mine = {
        "r1/footer": {"correctness": 8, "tests": 5, "readability": None},
        "r1/todo": {"correctness": 7, "tests": 6},
        "r1/never-graded": {"correctness": 2},
    }
    result = compare(mine, grader_scores(tmp_path, "r1"))  # type: ignore[arg-type]
    assert set(result["areas"]) == {"correctness", "tests"}
    correctness = result["areas"]["correctness"]
    assert correctness == {
        "compared": 2,
        "average_gap": 0.5,
        "within_a_point": 1.0,
        "grader_bias": -0.5,  # the grader gave todo 6 where the person gave 7
    }
    assert result["areas"]["tests"]["within_a_point"] == 0.5
    assert result["biggest_gaps"] == [(3, "r1/footer", "tests", 5, 8)]
    text = report(result)
    assert "- r1/footer tests: you 5, grader 8" in text
    assert report(compare({}, {})).startswith("No scores to compare yet")


def test_weighted_kappa_and_spearman_known_values() -> None:
    from experiments.calibrate import spearman, weighted_kappa

    same = [(3, 3), (7, 7), (9, 9)]
    assert weighted_kappa(same) == 1.0
    assert spearman(same) == pytest.approx(1.0)
    reversed_ = [(2, 9), (5, 5), (9, 2)]
    assert weighted_kappa(reversed_) < 0
    assert spearman(reversed_) == pytest.approx(-1.0)
    # Ties share their rank: still a perfect rank order
    assert spearman([(1, 2), (1, 2), (3, 5)]) == pytest.approx(1.0)


def test_a_constant_rater_is_the_baseline_to_beat(tmp_path: Path) -> None:
    from experiments.calibrate import agreement

    grades(tmp_path, footer=8, todo=8, about=7)
    grader = grader_scores(tmp_path, "r1")
    human = {
        "r1/footer": dict.fromkeys(AREAS, 8),
        "r1/todo": dict.fromkeys(AREAS, 9),
        "r1/about": dict.fromkeys(AREAS, 4),  # below the bar for the person only
    }
    result = agreement(human, grader)  # type: ignore[arg-type]
    assert result["pairs"] == 15
    assert result["constant_rater"] == {"score": 8, "within_a_point": 10 / 15}
    assert result["meets_bar_agreement"] == (2, 3)
    assert result["calibrated"] is False


def test_the_sample_form_is_blind(tmp_path: Path) -> None:
    from experiments.calibrate import VIEW, sample

    grades(tmp_path, footer=8, todo=6)
    result = {"tickets": {"footer": {"key": "BENCH-2"}, "todo": {"key": "BENCH-8"}}}
    (tmp_path / "rounds" / "r1" / "result.json").write_text(json.dumps(result))
    form = sample(tmp_path, ["r1"], 1, seed=3)
    ((key, entry),) = form.items()
    assert key in {"r1/footer", "r1/todo"}
    assert entry[VIEW].endswith(("diff main agent/BENCH-2", "diff main agent/BENCH-8"))
    assert {k: v for k, v in entry.items() if k != VIEW} == dict.fromkeys(AREAS)  # no scores
    assert sample(tmp_path, ["r1"], 1, seed=3) == form  # the same sample again
