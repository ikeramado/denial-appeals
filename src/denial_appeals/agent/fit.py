"""Learn the points of the formula from decided cases, and measure it on cases it never saw.

The years up to `--through` teach it. The later ones only measure it. The bands compare the
formula with cases left out of its training, in FOLDS turns, so they are not its own homework.
"""

import argparse
import itertools
import json
import math
import sys
from collections import Counter
from pathlib import Path

from denial_appeals.agent.formula import features, judge, probability
from denial_appeals.agent.judge import NOT_ENOUGH, read_jsonl
from denial_appeals.facts.schema import Facts

STRENGTH = 0.3  # how freely the points move from zero; chosen on the training years
MIN_CASES = 5  # a word of fewer decided cases than this gets no points
SWEEPS = 60
FOLDS = 5
EDGES = (0.0, 0.3, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0000001)


def names_of(facts: Facts) -> list[str]:
    return [n for _, _, names in features(facts) for n in names]


def fit(rows: list[list[str]], won: list[int]) -> dict:
    """Logistic regression with a penalty on large points, one point at a time (Newton's steps)."""
    count = Counter(n for names in rows for n in names)
    columns: dict[str, list[int]] = {n: [] for n in sorted(count) if count[n] >= MIN_CASES}
    for i, names in enumerate(rows):
        for n in names:
            if n in columns:
                columns[n].append(i)
    points = dict.fromkeys(columns, 0.0)
    if not won:
        raise ValueError("no decided cases to learn from")
    rate = sum(won) / len(won)
    if rate in (0.0, 1.0):
        raise ValueError(
            f"all {len(won)} cases to learn from have the same result; nothing to learn"
        )
    start = math.log(rate / (1 - rate))
    score = [start] * len(rows)
    everyone = list(range(len(rows)))
    for _ in range(SWEEPS):
        biggest = 0.0
        for name, cases in [(None, everyone), *columns.items()]:
            old = start if name is None else points[name]
            pull = 0.0 if name is None else old / STRENGTH
            bend = 0.0 if name is None else 1 / STRENGTH
            for i in cases:
                p = probability(score[i])
                pull += p - won[i]
                bend += p * (1 - p)
            step = -pull / bend
            for i in cases:
                score[i] += step
            if name is None:
                start += step
            else:
                points[name] += step
            biggest = max(biggest, abs(step))
        if biggest < 1e-4:
            break
    return {"start": round(start, 4), "points": {n: round(v, 4) for n, v in points.items()}}


def measure(pairs: list[tuple[float, int]]) -> dict:
    return {
        "cases": len(pairs),
        "won": sum(y for _, y in pairs),
        "brier": round(sum((p - y) ** 2 for p, y in pairs) / len(pairs), 4),
        "right": round(sum((p >= 0.5) == bool(y) for p, y in pairs) / len(pairs), 4),
    }


def bands(pairs: list[tuple[float, int]]) -> list[dict]:
    out = []
    for low, high in itertools.pairwise(EDGES):
        inside = [y for p, y in pairs if low <= p < high]
        out.append({"from": low, "to": high, "cases": len(inside), "won": sum(inside)})
    return out


def build(cases: list[tuple[Facts, int, int]], through: int) -> dict:
    """The formula from (facts, year, won) of each decided case."""
    learn = [(f, y) for f, year, y in cases if year <= through]
    later = [(f, y) for f, year, y in cases if year > through]
    rows, won = [names_of(f) for f, _ in learn], [y for _, y in learn]
    left_out = []
    for turn in range(FOLDS):
        part = fit(
            [r for i, r in enumerate(rows) if i % FOLDS != turn],
            [y for i, y in enumerate(won) if i % FOLDS != turn],
        )
        for i, (facts, y) in enumerate(learn):
            if i % FOLDS == turn:
                result = judge(facts, part)
                if result.answer != NOT_ENOUGH:
                    left_out.append((result.probability, y))
    made = fit(rows, won)
    tested = [(judge(f, made), y) for f, y in later]
    made["through"] = through
    made["learned_from"] = len(learn)
    made["left_out"] = measure(left_out)
    made["tested_all"] = measure([(r.probability, y) for r, y in tested])
    made["tested_answered"] = measure(
        [(r.probability, y) for r, y in tested if r.answer != NOT_ENOUGH]
    )
    made["bands"] = bands(left_out)
    return made


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="denial_appeals.agent.fit")
    parser.add_argument("--facts", required=True, type=Path, nargs="+")
    parser.add_argument("--labels", required=True, type=Path, nargs="+")
    parser.add_argument("--through", required=True, type=int, help="the last year it learns from")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    labels = {r["case_id"]: r for path in args.labels for r in read_jsonl(path)}
    cases = {}
    for path in args.facts:
        for row in read_jsonl(path):
            label = labels.get(row["case_id"])
            if row.get("status") == "ok" and label is not None:
                facts = Facts.from_dict(row["facts"])
                cases[row["case_id"]] = (facts, label["year"], int(label["overturned"]))
    try:
        made = build([cases[k] for k in sorted(cases)], args.through)
    except ValueError as error:
        print(f"cannot fit the formula: {error}", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(made, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for name in ("learned_from", "left_out", "tested_all", "tested_answered", "bands"):
        print(name, json.dumps(made[name]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
