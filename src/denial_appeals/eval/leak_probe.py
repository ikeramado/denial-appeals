"""Probe the facts for leaks and write a report a person reads before a result is published.

python -m denial_appeals.eval.leak_probe --dev-facts F --dev-cases C --dev-labels L \
    --holdout-facts H --out R

The lexicon gate reads every fact of the held-out facts file and no held-out label.
"""

import argparse
import json
import math
import random
import re
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from denial_appeals.facts.leaks import find_leaks

DEV_YEAR = 2024
FOLDS = 5
SEED = 0
TOP_WORDS = 20
LAST_LINE = "A person must read this report before any result is published."

_WORD = re.compile(r"[a-z0-9]+")
_FIELDS = (
    "age_range",
    "requested_service",
    "diagnosis",
    "history",
    "prior_treatments",
    "plan_denial_reason",
)


class Refused(Exception):
    """An input is missing or malformed."""


Item = tuple[str, str, bool]  # case_id, text, overturned


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


class NaiveBayes:
    """Multinomial naive Bayes over lowercase words with add-one smoothing."""

    def __init__(self, items: list[Item]):
        self.counts = {True: Counter(), False: Counter()}
        docs = {True: 0, False: 0}
        for _, text, label in items:
            self.counts[label].update(words(text))
            docs[label] += 1
        self.vocab = set(self.counts[True]) | set(self.counts[False])
        total = len(items) or 1
        self.prior = {k: math.log((docs[k] + 1) / (total + 2)) for k in docs}
        self.totals = {k: sum(self.counts[k].values()) for k in docs}

    def logp(self, word: str, label: bool) -> float:
        return math.log((self.counts[label][word] + 1) / (self.totals[label] + len(self.vocab) + 1))

    def score(self, text: str) -> float:
        """Log-odds of overturned; above zero predicts overturned."""
        s = self.prior[True] - self.prior[False]
        for w in words(text):
            if w in self.vocab:
                s += self.logp(w, True) - self.logp(w, False)
        return s

    def top_words(self, label: bool, n: int = TOP_WORDS) -> list[str]:
        other = not label
        ranked = sorted(
            self.vocab,
            key=lambda w: (-(self.logp(w, label) - self.logp(w, other)), w),
        )
        return ranked[:n]


def folds(n: int, k: int = FOLDS, seed: int = SEED) -> list[list[int]]:
    order = list(range(n))
    random.Random(seed).shuffle(order)
    return [sorted(order[i::k]) for i in range(k)]


def cross_validate(
    items: list[Item],
    k: int = FOLDS,
    seed: int = SEED,
    train: Callable[[list[Item]], NaiveBayes] = NaiveBayes,
) -> list[float]:
    """Score each item with a model trained on the other folds only."""
    if len(items) < 2:
        raise Refused(f"need at least 2 cases, got {len(items)}")
    k = min(k, len(items))
    scores = [0.0] * len(items)
    for fold in folds(len(items), k, seed):
        held = set(fold)
        model = train([it for i, it in enumerate(items) if i not in held])
        for i in fold:
            scores[i] = model.score(items[i][1])
    return scores


def auc(scores: list[float], labels: list[bool]) -> float:
    """Area under the ROC curve by ranks, ties counted half."""
    pos = sum(labels)
    neg = len(labels) - pos
    if pos == 0 or neg == 0:
        return math.nan  # one result only: there is no area to compute
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        rank_sum += avg * sum(labels[order[m]] for m in range(i, j + 1))
        i = j + 1
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def measure(items: list[Item], k: int = FOLDS, seed: int = SEED) -> dict:
    """Cross-validated accuracy and area; below 2 cases there is nothing to hold out (n/a)."""
    labels = [it[2] for it in items]
    if len(items) >= 2:
        scores = cross_validate(items, k, seed)
        accuracy = sum((s > 0) == y for s, y in zip(scores, labels)) / len(items)
        area = auc(scores, labels)
    else:
        accuracy = area = math.nan
    share = max(sum(labels), len(labels) - sum(labels)) / len(labels) if labels else math.nan
    model = NaiveBayes(items)
    return {
        "n": len(items),
        "accuracy": accuracy,
        "auc": area,
        "larger_class_share": share,
        "top_overturned": model.top_words(True),
        "top_upheld": model.top_words(False),
    }


def _strings(value) -> list[str]:
    """Every string a fact holds, at any depth: list items, and the keys and values of a mapping.

    A number, a bool or null holds no word, so it gives nothing.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in _strings(k) + _strings(v)]
    return []


def fact_text(facts: dict) -> str:
    """Every fact of a case as one text: the schema's fields first, then any other key."""
    names = [n for n in _FIELDS if n in facts]
    names += sorted(n for n in facts if n not in _FIELDS and n != "case_id")
    return " ".join(s for n in names for s in _strings(facts[n]))


def gate(facts: dict[str, dict]) -> list[tuple[str, str, str]]:
    """Return (case_id, field, term) for every fact that hits the lexicon."""
    hits = []
    for case_id, record in facts.items():
        for name, value in record.items():
            if name == "case_id":
                continue
            for span in _strings(value):
                hits.extend((case_id, name, t) for t in find_leaks(span))
    return hits


def read_jsonl(path: Path) -> list[dict]:
    """A JSON Lines file of objects; a file holding one JSON list of objects is read too."""
    try:
        text = Path(path).read_text(encoding="utf-8")
        stripped = text.strip()
        if stripped.startswith("["):
            rows = json.loads(stripped)
        else:
            rows = [json.loads(x) for x in text.splitlines() if x.strip()]
    except (OSError, ValueError) as err:
        raise Refused(f"{path}: {err}") from None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise Refused(f"{path}: a line is not an object")
    return rows


def _first(row: dict, *names: str):
    for name in names:
        if name in row:
            return row[name]
    raise Refused(f"malformed row: none of {', '.join(names)} in {sorted(row)}")


def read_facts(path: Path) -> dict[str, dict]:
    """The facts of each case, by case_id.

    A line is as extract writes it (the facts under `facts`, null for a case with none) or a
    facts record itself. A record must be an object with a case_id, its own or its line's.
    No two records share a case_id: a duplicate would hide the other's facts from the gate.
    Any other key of a record is kept and read by the gate: a fact the schema does not
    name is still a fact.
    """
    out: dict[str, dict] = {}
    for row in read_jsonl(path):
        if "facts" in row:
            facts = row["facts"]
            if facts is None:
                continue
            if not isinstance(facts, dict):
                raise Refused(f"{path}: malformed facts: a record is not an object")
        else:
            facts = row
        case_id = facts.get("case_id", row.get("case_id"))
        if case_id is None:
            raise Refused(f"{path}: malformed facts: a record has no case_id")
        if str(case_id) in out:
            raise Refused(f"{path}: malformed facts: case_id {case_id} has two records")
        out[str(case_id)] = facts
    return out


def _overturned(row: dict) -> bool:
    value = _first(row, "overturned", "Overturned", "determination", "Determination")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low.startswith("overturn") or low == "true":
            return True
        if low.startswith("uph") or low == "false":
            return False
    raise Refused(f"malformed label: {value!r}")


def _is_dev(*rows: dict) -> bool:
    """A case is a dev case when its year is 2024; a file that carries no year is the dev file."""
    for row in rows:
        for name in ("year", "ReportYear"):
            if row.get(name) is not None:
                try:
                    return int(row[name]) == DEV_YEAR
                except (TypeError, ValueError):
                    raise Refused(f"malformed year: {row[name]!r}") from None
    return True


def dev_items(
    facts_path: Path, cases_path: Path, labels_path: Path
) -> tuple[list[Item], list[Item]]:
    """The 2024 cases with facts and a label: (facts items, full-text items), same cases."""
    facts = read_facts(facts_path)
    cases = {str(_first(c, "case_id", "ReferenceID")): c for c in read_jsonl(cases_path)}
    labels = {str(_first(r, "case_id", "ReferenceID")): r for r in read_jsonl(labels_path)}
    # The year is the case's own; a labels file that carries one stands in when it has none.
    ids = sorted(i for i in set(facts) & set(cases) & set(labels) if _is_dev(cases[i], labels[i]))
    result = {i: _overturned(labels[i]) for i in ids}
    on_facts = [(i, fact_text(facts[i]), result[i]) for i in ids]
    on_text = [(i, str(_first(cases[i], "findings", "Findings") or ""), result[i]) for i in ids]
    return on_facts, on_text


def _pct(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{100 * x:.1f}%"


def _area(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x:.3f}"


def _section(title: str, m: dict) -> list[str]:
    return [
        f"## {title}",
        "",
        f"- cases: {m['n']}",
        f"- accuracy: {_pct(m['accuracy'])}",
        f"- area under the ROC curve: {_area(m['auc'])}",
        f"- share of the larger class: {_pct(m['larger_class_share'])}",
        f"- top {TOP_WORDS} words for overturned: {', '.join(m['top_overturned'])}",
        f"- top {TOP_WORDS} words for upheld: {', '.join(m['top_upheld'])}",
        "",
    ]


def render(facts_m: dict, text_m: dict, hits: list[tuple[str, str, str]], n_holdout: int) -> str:
    out = [
        "# Leak probe",
        "",
        (
            f"Naive Bayes over lowercase words, add-one smoothing, {FOLDS} folds, seed {SEED}, "
            f"{DEV_YEAR} cases only. Each case is predicted by a model that did not train on it."
        ),
        "",
    ]
    out += _section("Facts", facts_m)
    out += _section("Full text (uncut findings)", text_m)
    out += [f"## Lexicon gate on the held-out facts ({n_holdout} cases)", ""]
    if hits:
        out.append(f"FAILED: {len(hits)} hits")
        out += [f"- case_id {c}, field {f}, term {t}" for c, f, t in hits]
    else:
        out.append("PASSED: zero hits")
    out += ["", LAST_LINE, ""]
    return "\n".join(out)


def run(dev_facts, dev_cases, dev_labels, holdout_facts) -> tuple[str, int]:
    on_facts, on_text = dev_items(Path(dev_facts), Path(dev_cases), Path(dev_labels))
    holdout = read_facts(Path(holdout_facts))
    hits = gate(holdout)
    report = render(measure(on_facts), measure(on_text), hits, len(holdout))
    return report, len(hits)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="denial_appeals.eval.leak_probe")
    for name in ("dev-facts", "dev-cases", "dev-labels", "holdout-facts", "out"):
        ap.add_argument(f"--{name}", required=True, type=Path)
    args = ap.parse_args(argv)
    try:
        report, hits = run(args.dev_facts, args.dev_cases, args.dev_labels, args.holdout_facts)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    except (Refused, OSError) as err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    print(report)
    if hits:
        print(report, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
