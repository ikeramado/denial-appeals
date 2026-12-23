"""python -m denial_appeals.eval.score --answers A --labels L --history H --out DIR

Writes DIR/report.md and DIR/score.json, then prints the report.
"""

import argparse
import json
import sys
from pathlib import Path

from denial_appeals.eval.report import render
from denial_appeals.eval.scorer import Refused, score


def read_jsonl(path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except (OSError, ValueError) as err:
        raise Refused(f"{path}: {err}") from None


def run(answers, labels, history) -> dict:
    try:
        return score(read_jsonl(answers), read_jsonl(labels), read_jsonl(history))
    except (KeyError, TypeError, AttributeError) as err:
        raise Refused(f"malformed row: {err!r}") from None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="denial_appeals.eval.score")
    for name in ("answers", "labels", "history", "out"):
        ap.add_argument(f"--{name}", required=True)
    args = ap.parse_args(argv)
    try:
        result = run(args.answers, args.labels, args.history)
        files = {
            "score.json": json.dumps(result, indent=2) + "\n",
            "report.md": render(result),
        }
        write_all(Path(args.out), files)
    except (Refused, OSError) as err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    print(files["report.md"], end="")
    return 0


def write_all(out: Path, files: dict[str, str]) -> None:
    """Write every file or none: temporary files first, then renames."""
    out.mkdir(parents=True, exist_ok=True)
    temps = {name: out / f".{name}.tmp" for name in files}
    done = []
    try:
        for name, text in files.items():
            temps[name].write_text(text, encoding="utf-8")
        for name in files:
            temps[name].replace(out / name)
            done.append(out / name)
    except OSError:
        for path in done:
            path.unlink(missing_ok=True)
        raise
    finally:
        for path in temps.values():
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
