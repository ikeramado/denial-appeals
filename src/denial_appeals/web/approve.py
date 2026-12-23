"""The one place the pages reach the approval: the letter's state, its approval, its bytes.

This module imports no model code (no SDK, no client, no reading, extraction, judging or
drafting), so what approves a letter cannot also write one.
"""

import hashlib
from pathlib import Path

from denial_appeals.approval import log as approval_log
from denial_appeals.approval import state

READY = state.READY
DRAFT = state.DRAFT
NotApproved = state.NotApproved
LogError = approval_log.LogError
MAX_NAME_CHARS = 200


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def status(letter: Path, log: Path) -> str:
    """`state.status`; raises LogError when the log is altered."""
    return state.status(letter, log)


def approve(letter: Path, log: Path, by: str, shown_sha256: str) -> None:
    """Approve the letter as shown. Raises NotApproved, OSError or LogError; records nothing then."""
    by = by.strip() if isinstance(by, str) else ""
    if len(by) > MAX_NAME_CHARS or any(not c.isprintable() for c in by):
        raise NotApproved("the name must be one short line")
    state.approve(letter, log, by, shown_sha256)


def edited(letter: Path, log: Path) -> None:
    """After an edit: record that an approved letter changed, as the command line does."""
    last = state.last_event(letter, log)
    if last is None or last["event"] != "approved":
        return
    if state.status(letter, log) == state.DRAFT:
        try:
            current = sha256(state.read_bytes(letter))
        except OSError:
            current = "unreadable"
        approval_log.append(log, "changed", state.draft_key(letter), current, "edit")


def approved_bytes(letter: Path, log: Path) -> bytes | None:
    """The exact bytes that were approved, or None while the letter is a draft.

    The bytes are read once and checked against the approval, so what is returned is what
    the person approved.
    """
    last = state.last_event(letter, log)
    if last is None or last["event"] != "approved":
        return None
    try:
        data = state.read_bytes(letter)
    except OSError:
        return None
    return data if sha256(data) == last["sha256"] else None
