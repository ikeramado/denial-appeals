"""A draft is in one of two states, computed from the log and the file each time."""

import hashlib
import hmac
import os
import stat
from pathlib import Path

from denial_appeals.approval import log as approval_log

DRAFT = "draft"
READY = "approved and ready"
STATES = (DRAFT, READY)


def read_bytes(draft: Path) -> bytes:
    """Read a regular file, refusing a symbolic link. Raise OSError otherwise."""
    descriptor = os.open(draft, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{draft}: not a regular file")
        return handle.read()


def draft_key(draft: Path) -> str:
    return str(draft.resolve())


def last_event(draft: Path, log: Path) -> dict | None:
    key = draft_key(draft)
    found = None
    for entry in approval_log.read(log):
        if entry["draft"] == key:
            found = entry
    return found


def status(draft: Path, log: Path) -> str:
    """`approved and ready` only if the draft's last event is an approval of its current bytes.

    Raises approval_log.LogError when the log is altered.
    """
    last = last_event(draft, log)
    try:
        current = hashlib.sha256(read_bytes(draft)).hexdigest()
    except OSError:
        return DRAFT
    if last is not None and last["event"] == "approved" and last["sha256"] == current:
        return READY
    return DRAFT


class NotApproved(ValueError):
    """The approval is refused: the name is empty, or the letter is not the one that was shown."""


def approve(draft: Path, log: Path, by: str, shown_sha256: str) -> dict:
    """Record `approved` only when `shown_sha256` is the SHA-256 of the file's current bytes.

    Raises NotApproved (nothing recorded) for an empty name or another hash, OSError for a draft
    that cannot be read, and approval_log.LogError when the log is altered.
    """
    by = by.strip() if isinstance(by, str) else ""
    if not by:
        raise NotApproved("the name is empty")
    current = hashlib.sha256(read_bytes(draft)).hexdigest()
    if not isinstance(shown_sha256, str) or not hmac.compare_digest(
        shown_sha256.strip().lower(), current
    ):
        raise NotApproved("the letter changed since it was shown")
    return approval_log.append(log, "approved", draft_key(draft), current, by)
