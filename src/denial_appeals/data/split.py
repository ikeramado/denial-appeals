"""Split the downloaded IMR cases into tuning and held-out sets, results apart."""

import json
import os
import re
import sys
from pathlib import Path

DEFAULT_RAW = Path("data/raw/imr.jsonl")
DEFAULT_OUT = Path("data/split")
HOLDOUT_FROM = 2025
DEV_YEAR = 2024

_MARKER = re.compile(r"final result\s*:", re.IGNORECASE)
_CREDENTIALS = re.compile(r"credentials", re.IGNORECASE)
_OVERTURN = re.compile(r"overturn", re.IGNORECASE)
_UPHELD = re.compile(r"uph[eo]ld", re.IGNORECASE)


def _overturned(determination: str | None) -> bool:
    determination = determination or ""
    if determination.startswith("Overturned"):
        return True
    if determination.startswith("Upheld"):
        return False
    raise ValueError(f"unknown Determination: {determination[:30]!r}")


def _label_conflict(findings: str | None, overturned: bool) -> bool:
    if not findings:  # the API returns null for an empty text field
        return False
    marker = _MARKER.search(findings)
    if marker is None:
        return False
    text = findings[marker.end() :]
    cut = _CREDENTIALS.search(text)
    if cut is not None:
        text = text[: cut.start()]
    has_over = _OVERTURN.search(text) is not None
    has_up = _UPHELD.search(text) is not None
    if has_over == has_up:
        return False
    return has_over != overturned


def _read(raw: Path) -> list[dict]:
    with open(raw, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _dedupe(rows: list[dict]) -> tuple[list[dict], int, int]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["ReferenceID"], []).append(row)
    kept: list[dict] = []
    merged = dropped = 0
    for group in groups.values():
        distinct = {
            json.dumps({k: v for k, v in r.items() if k != "_id"}, sort_keys=True) for r in group
        }
        if len(distinct) == 1:
            kept.append(group[0])
            merged += len(group) - 1
        else:
            dropped += len(group)
    return kept, merged, dropped


def _write(path: Path, lines: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in lines)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def split(raw: Path, out: Path) -> dict:
    rows, merged, dropped = _dedupe(_read(Path(raw)))
    cases: dict[str, list[dict]] = {"dev": [], "holdout": []}
    labels: dict[str, list[dict]] = {"dev": [], "holdout": []}
    history: dict[int, dict] = {}
    conflicts = 0
    for row in rows:
        year = int(row["ReportYear"])
        overturned = _overturned(row["Determination"])
        conflict = _label_conflict(row["Findings"], overturned)
        conflicts += conflict
        if year < HOLDOUT_FROM:
            h = history.setdefault(year, {"year": year, "total": 0, "overturned": 0})
            h["total"] += 1
            h["overturned"] += overturned
        if year == DEV_YEAR:
            part = "dev"
        elif year >= HOLDOUT_FROM:
            part = "holdout"
        else:
            continue
        cases[part].append(
            {
                "case_id": row["ReferenceID"],
                "year": year,
                "subcategory": row["TreatmentSubCategory"],
                "age_range": row["AgeRange"],
                "findings": row["Findings"],
            }
        )
        labels[part].append(
            {
                "case_id": row["ReferenceID"],
                "year": year,
                "overturned": overturned,
                "label_conflict": conflict,
            }
        )
    out = Path(out)
    for part in ("dev", "holdout"):
        _write(out / "cases" / f"{part}.jsonl", sorted(cases[part], key=lambda r: r["case_id"]))
        _write(out / "labels" / f"{part}.jsonl", sorted(labels[part], key=lambda r: r["case_id"]))
    _write(out / "history.jsonl", [history[y] for y in sorted(history)])
    return {
        "dev": len(cases["dev"]),
        "holdout": len(cases["holdout"]),
        "history": len(history),
        "duplicates_merged": merged,
        "duplicates_dropped": dropped,
        "label_conflicts": conflicts,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", nargs="?", type=Path, default=DEFAULT_RAW)
    parser.add_argument("out", nargs="?", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        summary = split(args.raw, args.out)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"split failed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
