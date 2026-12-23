"""Command line: `approve DRAFT --log LOG --by NAME` and `status DRAFT --log LOG`."""

import argparse
import hashlib
import sys
from pathlib import Path

from denial_appeals.approval import log as approval_log
from denial_appeals.approval import state

PREFIX = 12


def visible(data: bytes) -> str:
    """The text with every character that prints nothing, or moves the cursor, written out.

    A terminal obeys an escape sequence, so a draft could otherwise hide or repaint
    part of itself on the screen of the person who approves it.
    """
    text = data.decode("utf-8", errors="backslashreplace")
    return "".join(
        c if c in "\n\t" or c.isprintable() else c.encode("unicode_escape").decode("ascii")
        for c in text
    )


def _refuse(message: str) -> int:
    print(f"refused: {message}", file=sys.stderr)
    return 1


def _approve(draft: Path, log: Path, by: str) -> int:
    try:
        approval_log.read(log)
    except approval_log.LogError as error:
        return _refuse(str(error))
    by = by.strip()
    if not by:
        return _refuse("the name is empty")
    if not sys.stdin.isatty():
        return _refuse("standard input is not a terminal")
    try:
        if state.status(draft, log) == state.READY:
            print("already approved and ready; nothing changed")
            return 0
        shown = state.read_bytes(draft)
    except (OSError, approval_log.LogError) as error:
        return _refuse(str(error))
    digest = hashlib.sha256(shown).hexdigest()
    print(visible(shown))
    print(f"\nsha256: {digest}")
    try:
        answer = input(f"Type the first {PREFIX} characters of the hash to approve: ")
    except EOFError:
        answer = ""
    if answer.strip() != digest[:PREFIX]:
        return _refuse("the answer does not match")
    try:
        again = hashlib.sha256(state.read_bytes(draft)).hexdigest()
    except OSError as error:
        return _refuse(str(error))
    if again != digest:
        return _refuse("the draft changed after it was shown")
    try:
        approval_log.append(log, "approved", state.draft_key(draft), digest, by)
    except approval_log.LogError as error:
        return _refuse(str(error))
    print(state.READY)
    return 0


def _status(draft: Path, log: Path) -> int:
    try:
        last = state.last_event(draft, log)
        result = state.status(draft, log)
        if result == state.DRAFT and last is not None and last["event"] == "approved":
            try:
                current = hashlib.sha256(state.read_bytes(draft)).hexdigest()
            except OSError:
                current = "unreadable"
            approval_log.append(log, "changed", state.draft_key(draft), current, "status")
    except approval_log.LogError as error:
        return _refuse(str(error))
    print(result)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="denial_appeals.approval.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    approve = commands.add_parser("approve")
    approve.add_argument("draft", type=Path)
    approve.add_argument("--log", type=Path, required=True)
    approve.add_argument("--by", required=True)
    status = commands.add_parser("status")
    status.add_argument("draft", type=Path)
    status.add_argument("--log", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "approve":
        return _approve(args.draft, args.log, args.by)
    return _status(args.draft, args.log)


if __name__ == "__main__":
    sys.exit(main())
