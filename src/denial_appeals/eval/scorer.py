"""Brier score, accuracy, coverage and the paired bootstrap interval."""

import math
import random

from denial_appeals.eval.baseline import rates

SEED = 20261221
RESAMPLES = 10_000
ANSWERS = ("appeal", "do_not_appeal")
STATUSES = ("answered", "excluded", "failed")


class Refused(ValueError):
    """An input the scorer refuses."""


def _unique(rows: list[dict], name: str) -> dict:
    out = {}
    for row in rows:
        try:
            case_id = row["case_id"]
        except (KeyError, TypeError):
            raise Refused(f"a {name} row has no case_id") from None
        if case_id in out:
            raise Refused(f"case_id {case_id} repeats in the {name}")
        out[case_id] = row
    return out


def percentile(values: list[float], q: float) -> float:
    """Linear interpolation between order statistics; q in 0..100."""
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100
    low = math.floor(pos)
    high = math.ceil(pos)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def bootstrap(diffs: list[float]) -> tuple[float, float, float]:
    """Mean, 2.5 and 97.5 percentiles of the mean over paired resamples."""
    rng = random.Random(SEED)
    n = len(diffs)
    means = []
    for _ in range(RESAMPLES):
        means.append(math.fsum(diffs[rng.randrange(n)] for _ in range(n)) / n)
    return math.fsum(diffs) / n, percentile(means, 2.5), percentile(means, 97.5)


def score(answers: list[dict], labels: list[dict], history: list[dict]) -> dict:
    try:
        rate = rates(history)
    except (ValueError, KeyError, TypeError) as err:
        raise Refused(f"history: {err}") from None
    by_answer = _unique(answers, "answers")
    by_label = _unique(labels, "labels")
    for case_id in by_answer:
        if case_id not in by_label:
            raise Refused(f"answer {case_id} has no label")
    for case_id in by_label:
        if case_id not in by_answer:
            raise Refused(f"label {case_id} has no answer")
    years = {row["year"] for row in history}
    agent, last, every = [], [], []  # (probability, outcome)
    excluded = failed = abstained = conflicts = answered = 0
    for case_id, ans in by_answer.items():
        lab = by_label[case_id]
        if isinstance(lab["year"], bool) or not isinstance(lab["year"], int):
            raise Refused(f"label {case_id} has a year that is not an integer")
        if not isinstance(lab["overturned"], bool):
            raise Refused(f"label {case_id} has an overturned that is not true or false")
        if lab["year"] in years:
            raise Refused(f"label {case_id} has year {lab['year']}, which is in the history")
        status = ans.get("status")
        if status not in STATUSES:
            raise Refused(f"answer {case_id} has status {status!r}")
        if status == "excluded":
            excluded += 1
            continue
        y = 1.0 if lab["overturned"] else 0.0
        if lab.get("label_conflict"):
            conflicts += 1
        p = rate.last_year
        if status == "failed":
            failed += 1
        elif ans.get("answer") == "not_enough_information":
            abstained += 1
        elif ans.get("answer") in ANSWERS:
            p = ans.get("probability")
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
                raise Refused(f"answer {case_id} has no probability in 0..1")
            answered += 1
        else:
            raise Refused(f"answer {case_id} is answered with {ans.get('answer')!r}")
        agent.append((p, y))
        last.append((rate.last_year, y))
        every.append((rate.all_years, y))
    n = len(agent)
    if n == 0:
        raise Refused("no case is left to score")

    def brier(pairs):
        return math.fsum((p - y) ** 2 for p, y in pairs) / n

    def acc(pairs):
        return sum((p >= 0.5) == (y == 1.0) for p, y in pairs) / n

    diffs = [(a[0] - a[1]) ** 2 - (b[0] - b[1]) ** 2 for a, b in zip(agent, last)]
    mean, low, high = bootstrap(diffs)
    return {
        "n": n,
        "excluded": excluded,
        "failed": failed,
        "abstained": abstained,
        "label_conflicts": conflicts,
        "coverage": answered / n,
        "agent_brier": brier(agent),
        "agent_accuracy": acc(agent),
        "last_year_rate": rate.last_year,
        "last_year_brier": brier(last),
        "last_year_accuracy": acc(last),
        "all_years_rate": rate.all_years,
        "all_years_brier": brier(every),
        "all_years_accuracy": acc(every),
        "diff_mean": mean,
        "diff_low": low,
        "diff_high": high,
        "beats_baseline": high < 0,
    }
