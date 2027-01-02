"""Does the grader agree with a person? Compare its scores with yours.

    cd backend && uv run python -m experiments.calibrate --sample 8 quality-3
    # score each ticket in .work/calibration.json without looking at the grader's scores
    # (each entry says how to see the change), then
    uv run python -m experiments.calibrate

The grader (agents/grader.py) is only useful as a yardstick if its numbers mean what a
person's would. The form is blind: it holds the tickets and how to view each change,
never the grader's scores. Then this prints, per area and overall:
- quadratic-weighted Cohen's kappa and Spearman's rho between you and the grader;
- the share within a point, next to what a constant rater would get (the grader's most
  common score, every time): scores bunch at 7-9, so "within a point" alone is nearly
  free;
- meets-bar agreement: on how many tickets you and the grader agree it meets the bar.
Calibrated means kappa >= 0.6 and meets-bar agreement on at least 7 of 8 tickets. Until
then RESULTS.md labels the grades uncalibrated.

No model calls: it only reads grades.json files and your scores.
"""

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

from agents.rubric import AREAS, BAR
from experiments.bench import WORK

SCORES = WORK / "calibration.json"
CLOSE = 1  # a person and the grader within this many points agree
KAPPA_BAR = 0.6  # weighted kappa at least this: substantial agreement
BAR_AGREEMENT = 7 / 8  # tickets where both agree on "meets the bar"
VIEW = "_view"  # in the form: how to see the change, not a score

HumanScores = dict[str, dict[str, int | None]]  # "round/ticket" -> area -> score


def grader_scores(work: Path, round_name: str) -> dict[str, dict[str, int]]:
    """A round's grades as "round/ticket" -> area -> score (graded tickets only)."""
    grades: dict[str, Any] = json.loads((work / "rounds" / round_name / "grades.json").read_text())
    return {
        f"{round_name}/{ticket}": {s["area"]: s["score"] for s in row["grade"]["scores"]}
        for ticket, row in grades.items()
        if "grade" in row
    }


def template(work: Path, rounds: list[str], existing: HumanScores) -> HumanScores:
    """A blank form with every graded ticket of these rounds; scores already given stay."""
    blank: HumanScores = {}
    for round_name in rounds:
        for key in grader_scores(work, round_name):
            blank[key] = {area: existing.get(key, {}).get(area) for area in AREAS}
    return {**existing, **blank}


def sample(work: Path, rounds: list[str], n: int, seed: int = 0) -> dict[str, Any]:
    """A blind form: n graded tickets from these rounds, each with how to view its change
    and a blank score per area. Never the grader's scores."""
    graded = sorted(key for name in rounds for key in grader_scores(work, name))
    chosen = sorted(random.Random(seed).sample(graded, min(n, len(graded))))  # noqa: S311
    form: dict[str, Any] = {}
    for key in chosen:
        round_name, ticket = key.split("/", 1)
        result = json.loads((work / "rounds" / round_name / "result.json").read_text())
        repo = work / "rounds" / round_name / "repo.git"
        branch = f"agent/{result['tickets'][ticket]['key']}"
        form[key] = {
            VIEW: f"git --git-dir={repo} diff main {branch}",
            **dict.fromkeys(AREAS),
        }
    return form


def _scores(entry: dict[str, Any]) -> dict[str, int | None]:
    return {a: entry.get(a) for a in AREAS}


def weighted_kappa(pairs: list[tuple[int, int]], low: int = 1, high: int = 10) -> float:
    """Cohen's kappa with quadratic weights: 1 is perfect agreement, 0 is chance. Far
    misses cost more than near ones, as fits a 1-10 scale."""
    if not pairs:
        return float("nan")
    k = high - low + 1
    observed = [[0.0] * k for _ in range(k)]
    for a, b in pairs:
        observed[a - low][b - low] += 1
    total = len(pairs)
    rows = [sum(r) for r in observed]
    cols = [sum(observed[i][j] for i in range(k)) for j in range(k)]
    weight = [[(i - j) ** 2 / (k - 1) ** 2 for j in range(k)] for i in range(k)]
    seen = sum(weight[i][j] * observed[i][j] for i in range(k) for j in range(k)) / total
    chance = sum(weight[i][j] * rows[i] * cols[j] for i in range(k) for j in range(k))
    chance /= total * total
    return 1.0 if chance == 0 else 1 - seen / chance


def _ranks(values: list[int]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for m in range(i, j + 1):
            ranks[order[m]] = (i + j) / 2 + 1  # ties share their average rank
        i = j + 1
    return ranks


def spearman(pairs: list[tuple[int, int]]) -> float:
    """Spearman's rank correlation (ties averaged); nan when either side is constant."""
    if len(pairs) < 2:
        return float("nan")
    x, y = _ranks([a for a, _ in pairs]), _ranks([b for _, b in pairs])
    mx, my = sum(x) / len(x), sum(y) / len(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    vx = sum((a - mx) ** 2 for a in x) ** 0.5
    vy = sum((b - my) ** 2 for b in y) ** 0.5
    return float("nan") if vx == 0 or vy == 0 else cov / (vx * vy)


def agreement(human: dict[str, Any], grader: dict[str, dict[str, int]]) -> dict[str, Any]:
    """The calibration numbers over every (ticket, area) both scored."""
    pairs = [
        (mine, grader[key][area])
        for key, entry in human.items()
        if key in grader
        for area, mine in _scores(entry).items()
        if mine is not None
    ]
    within = sum(abs(a - b) <= CLOSE for a, b in pairs) / len(pairs) if pairs else 0.0
    usual = Counter(b for _, b in pairs).most_common(1)[0][0] if pairs else 0
    constant = sum(abs(a - usual) <= CLOSE for a, _ in pairs) / len(pairs) if pairs else 0.0
    tickets: list[tuple[bool, bool]] = []
    for key, entry in human.items():
        mine = [v for v in _scores(entry).values() if v is not None]
        if key in grader and len(mine) == len(AREAS):  # only fully scored tickets
            tickets.append((min(mine) >= BAR, min(grader[key].values()) >= BAR))
    bar_agree = sum(a == b for a, b in tickets)
    kappa = weighted_kappa(pairs)
    return {
        "pairs": len(pairs),
        "weighted_kappa": kappa,
        "spearman": spearman(pairs),
        "within_a_point": within,
        "constant_rater": {"score": usual, "within_a_point": constant},
        "meets_bar_agreement": (bar_agree, len(tickets)),
        "calibrated": bool(tickets)
        and kappa >= KAPPA_BAR
        and bar_agree / len(tickets) >= BAR_AGREEMENT,
    }


def compare(human: HumanScores, grader: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Per area: how many scores were compared, the average gap, the share within a
    point, and whether the grader runs high (+) or low (-); plus the biggest gaps."""
    areas: dict[str, dict[str, float]] = {}
    gaps: list[tuple[int, str, str, int, int]] = []
    for area in AREAS:
        pairs = [
            (key, mine, grader[key][area])
            for key, scores in human.items()
            if isinstance(mine := scores.get(area), int) and key in grader
        ]
        if not pairs:
            continue
        diffs = [theirs - mine for _, mine, theirs in pairs]
        areas[area] = {
            "compared": len(pairs),
            "average_gap": sum(abs(d) for d in diffs) / len(diffs),
            "within_a_point": sum(abs(d) <= CLOSE for d in diffs) / len(diffs),
            "grader_bias": sum(diffs) / len(diffs),
        }
        gaps += [(abs(t - m), key, area, m, t) for key, m, t in pairs if abs(t - m) > CLOSE]
    return {
        "areas": areas,
        "biggest_gaps": sorted(gaps, reverse=True)[:10],
        "overall": agreement(human, grader),
    }


def report(result: dict[str, Any]) -> str:
    if not result["areas"]:
        return "No scores to compare yet: fill in some numbers in calibration.json."
    lines = [f"{'area':<16}{'compared':>9}{'avg gap':>9}{'within 1':>10}{'grader bias':>13}"]
    for area, row in result["areas"].items():
        lines.append(
            f"{area:<16}{row['compared']:>9.0f}{row['average_gap']:>9.1f}"
            f"{row['within_a_point']:>10.0%}{row['grader_bias']:>+13.1f}"
        )
    overall = result.get("overall")
    if overall:
        agree, of = overall["meets_bar_agreement"]
        constant = overall["constant_rater"]
        lines += [
            "",
            f"Over {overall['pairs']} scores: weighted kappa {overall['weighted_kappa']:.2f}"
            f" (calibrated needs {KAPPA_BAR}), Spearman {overall['spearman']:.2f},"
            f" within a point {overall['within_a_point']:.0%}"
            f" (a constant {constant['score']} gets {constant['within_a_point']:.0%})",
            f"Meets-bar agreement: {agree} of {of} tickets (calibrated needs {BAR_AGREEMENT:.0%})",
            "CALIBRATED" if overall["calibrated"] else "NOT CALIBRATED: keep RESULTS labelled",
        ]
    if result["biggest_gaps"]:
        lines += ["", "Biggest disagreements (you vs the grader):"]
        lines += [
            f"- {key} {area}: you {mine}, grader {theirs}"
            for _, key, area, mine, theirs in result["biggest_gaps"]
        ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--template", nargs="+", metavar="ROUND", help="write a blank form")
    parser.add_argument(
        "--sample", type=int, metavar="N", help="with rounds: a blind form of N tickets"
    )
    parser.add_argument("rounds", nargs="*", help="rounds to sample from (with --sample)")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    existing: HumanScores = json.loads(SCORES.read_text()) if SCORES.exists() else {}
    if args.sample:
        if any(v is not None for e in existing.values() for k, v in e.items() if k != VIEW):
            raise SystemExit(f"{SCORES} already has scores: move it aside first")
        SCORES.write_text(json.dumps(sample(WORK, args.rounds, args.sample, args.seed), indent=2))
        print(f"Score each ticket blind (don't open grades.json): {SCORES}")
        return
    if args.template:
        SCORES.write_text(json.dumps(template(WORK, args.template, existing), indent=2))
        print(f"Fill in your scores: {SCORES}")
        return
    rounds = sorted({key.split("/")[0] for key in existing})
    grader = {k: v for name in rounds for k, v in grader_scores(WORK, name).items()}
    print(report(compare(existing, grader)))


if __name__ == "__main__":
    main()
