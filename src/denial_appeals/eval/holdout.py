"""python -m denial_appeals.eval.holdout FOLDER

A folder with a `check.py` or `run.py` passes when it, run from the current folder, exits 0.
A folder with `test_*.py` files passes when pytest, run from the current folder, passes them.
A folder with more than one of them must pass them all.
Any other folder is scored and compared with its `expected.json`.
"""

import json
import subprocess
import sys
from pathlib import Path

from denial_appeals.eval.score import run
from denial_appeals.eval.scorer import Refused

TOLERANCE = 1e-6
TIMEOUT = 240  # seconds for one script or one pytest run


def same(want, got) -> bool:
    if isinstance(want, bool) or isinstance(got, bool):
        return want is got
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return abs(want - got) <= TOLERANCE
    return want == got


def scripts(folder: Path) -> list[list[str]]:
    """The commands that run the folder's own scripts; none for a folder to score."""
    folder = folder.resolve()
    named = [folder / name for name in ("check.py", "run.py")]
    commands = [[sys.executable, str(path)] for path in named if path.is_file()]
    tests = sorted(str(path) for path in folder.glob("test_*.py"))
    if tests:
        # The folder may be read-only, so pytest keeps no cache in it.
        commands.append([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"])
        commands[-1] += ["--rootdir", str(folder), *tests]
    return commands


def passes(command: list[str]) -> bool:
    try:
        return subprocess.run(command, check=False, timeout=TIMEOUT).returncode == 0
    except subprocess.TimeoutExpired:
        print(f"refused: no end after {TIMEOUT} seconds", file=sys.stderr)
        return False


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: holdout FOLDER", file=sys.stderr)
        return 2
    folder = Path(args[0])
    commands = scripts(folder)
    if commands:
        return 0 if all(passes(command) for command in commands) else 1
    try:
        expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
        got = run(folder / "answers.jsonl", folder / "labels.jsonl", folder / "history.jsonl")
    except (Refused, OSError, ValueError) as err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    if not isinstance(expected, dict):
        print("refused: expected.json is not an object", file=sys.stderr)
        return 1
    bad = 0
    for key, want in expected.items():
        if key not in got:
            print(f"unknown key {key}", file=sys.stderr)
            bad += 1
        elif not same(want, got[key]):
            print(f"{key}: expected {want}, got {got[key]}", file=sys.stderr)
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
