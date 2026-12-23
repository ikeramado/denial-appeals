"""The approval log: one JSON line per entry, each carrying the SHA-256 of the line before.

This module opens the log only to read ("rb") or to append ("ab"); it never truncates,
rewrites or removes it. A changed, removed-from-the-middle or reordered earlier line breaks
the chain, and every read refuses the log and names the line.

What the chain detects: a changed, removed or reordered line that another line follows.

Limits (the chain is an unkeyed SHA-256, so the file alone cannot show these):
- a removed LAST line (or several last lines) leaves a valid chain, so it cannot be
detected from the file alone;
- a changed last line (nothing follows it to disagree) is not detected;
- anyone who can write the file can append a well-formed entry with a correct `previous`,
  including an `approved` entry no person made, or rewrite the whole file with a recomputed
  chain. Keeping the log writable only by the person is outside this module, and this module
  does not claim to detect any of these.
"""

import errno
import fcntl
import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

EVENTS = ("approved", "changed")
FIELDS = ("time", "event", "draft", "sha256", "by", "previous")
FIRST_PREVIOUS = "0" * 64
LOCK_WAIT = 10.0  # seconds an append waits for another one, then it is refused
LOCK_RETRY = 0.05  # seconds between two tries


class LogError(Exception):
    """The log is altered, unreadable or not a regular file."""


def _line_hash(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def _lines(log: Path) -> list[bytes]:
    if log.is_symlink():
        raise LogError(f"{log}: the log is a symbolic link")
    if not log.exists():
        return []
    try:
        with open(log, "rb") as handle:
            data = handle.read()
    except OSError as error:
        raise LogError(f"{log}: cannot read: {error}") from error
    if not data:
        return []
    lines = data.split(b"\n")
    if lines[-1] != b"":
        raise LogError(f"{log}: line {len(lines)} is not whole (no end of line)")
    lines.pop()
    return lines


def _check(log: Path, lines: list[bytes]) -> list[dict]:
    entries: list[dict] = []
    previous = FIRST_PREVIOUS
    for number, line in enumerate(lines, start=1):
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise LogError(f"{log}: line {number} is not JSON") from error
        if not isinstance(entry, dict) or set(entry) != set(FIELDS):
            raise LogError(f"{log}: line {number} does not have the fields {FIELDS}")
        if not all(isinstance(entry[name], str) for name in FIELDS):
            raise LogError(f"{log}: line {number} has a field that is not text")
        if entry["event"] not in EVENTS:
            raise LogError(f"{log}: line {number} has an unknown event")
        if entry["previous"] != previous:
            if number == 1:
                raise LogError(
                    f"{log}: line 1 does not start the log: line 1 was changed "
                    "or an earlier line was removed"
                )
            raise LogError(
                f"{log}: line {number} does not follow line {number - 1}: "
                f"line {number - 1} or an earlier line was changed, removed or reordered"
            )
        previous = _line_hash(line)
        entries.append(entry)
    return entries


def read(log: Path) -> list[dict]:
    """Return every entry after checking the whole chain; raise LogError naming the line."""
    return _check(log, _lines(log))


def _open_no_link(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW, 0o666)


def _lock(log: Path, handle) -> None:
    """Take the exclusive lock, released when the file closes; refuse after LOCK_WAIT."""
    end = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= end:
                raise LogError(f"{log}: the log is busy after {LOCK_WAIT} seconds") from None
        time.sleep(LOCK_RETRY)


def append(log: Path, event: str, draft: str, sha256: str, by: str) -> dict:
    """Check the chain, then append one whole line. Raise LogError if anything is wrong.

    An exclusive lock is held from the check through the write, so two appends at once
    cannot follow the same line and break the chain. The open itself refuses a symbolic
    link. It creates a missing log, which holds no line the check could refuse.
    """
    if event not in EVENTS:
        raise LogError(f"unknown event {event!r}")
    try:
        with open(log, "ab", opener=_open_no_link) as handle:
            _lock(log, handle)
            lines = _lines(log)
            _check(log, lines)
            entry = {
                "time": datetime.now(UTC).isoformat(),
                "event": event,
                "draft": draft,
                "sha256": sha256,
                "by": by,
                "previous": _line_hash(lines[-1]) if lines else FIRST_PREVIOUS,
            }
            line = json.dumps(entry).encode("utf-8") + b"\n"
            written = handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise LogError(f"{log}: the log is a symbolic link") from error
        raise LogError(f"{log}: cannot append: {error}") from error
    if written != len(line):
        raise LogError(f"{log}: the entry was not written whole")
    return entry
