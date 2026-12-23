"""Measure the committed formula on decided cases it did not learn from.

The base it is compared with gives every case the same probability, `--base`.
"""

import argparse
import json
import sys
from pathlib import Path

from denial_appeals.agent.fit import bands, measure
from denial_appeals.agent.formula import judge
from denial_appeals.agent.judge import read_jsonl
from denial_appeals.facts.schema import Facts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="denial_appeals.agent.measure")
    parser.add_argument("--facts", required=True, type=Path)
    parser.add_argument("--labels", required=True, type=Path)
    parser.add_argument("--base", required=True, type=float)
    args = parser.parse_args(argv)
    won = {r["case_id"]: int(r["overturned"]) for r in read_jsonl(args.labels)}
    rows = [r for r in read_jsonl(args.facts) if r["status"] == "ok"]
    unlabelled = [r["case_id"] for r in rows if r["case_id"] not in won]
    if unlabelled:
        print(f"no label for case_id {unlabelled[0]}", file=sys.stderr)
        return 1
    pairs = [
        (judge(Facts.from_dict(r["facts"])).probability, won[r["case_id"]]) for r in rows
    ]
    if not pairs:
        print("no case with facts to measure", file=sys.stderr)
        return 1
    print("formula", json.dumps(measure(pairs)))
    print("base", json.dumps(measure([(args.base, y) for _, y in pairs])))
    for band in bands(pairs):
        print("band", json.dumps(band))
    return 0


if __name__ == "__main__":
    sys.exit(main())
