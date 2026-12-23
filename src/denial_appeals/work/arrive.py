"""Take the files that arrive in two folders and make items of the queue from them.

`<home>/inbox/835` takes remittance files and `<home>/inbox/letters` takes letters. Whoever can
write there controls every name and byte, so a name is never trusted, a link or a folder or a
hidden file is never followed, and a file is read only after it has stopped changing.

A taken file is moved to `inbox/done` only after its items are stored. A journal file names the
file being taken, so a stop between the two steps and a start again adds nothing twice.
"""

import hashlib
import json
import os
import sqlite3
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from denial_appeals.docs import read as docs_read
from denial_appeals.era import parse as era_parse
from denial_appeals.era.parse import EraRefused
from denial_appeals.era.triage import triage
from denial_appeals.queue.db import (
    APPROVED,
    ARRIVED,
    CLOSED,
    STAFF,
    WAITING_LETTER,
    Item,
    Queue,
    claim_key,
)
from denial_appeals.web.store import Refused, Store, write_atomic
from denial_appeals.work.claims import same_member, same_payer

MAX_FILE_ERRORS = 3  # failures to store one file before it is refused
FILE_ERRORS = (
    OSError,
    LookupError,
    TypeError,
    ValueError,
    AttributeError,
    RuntimeError,
    sqlite3.Error,
)
MAX_NAME_BYTES = 200
MAX_NAME_TRIES = 1000  # names tried for a moved file before a random one is used
FOLDERS = ("835", "letters", "done", "refused")
JOURNAL = ".taking.json"
LETTER_LIMIT = max(docs_read.PDF_LIMIT, docs_read.IMAGE_LIMIT, docs_read.TEXT_LIMIT)
ANSWERED_AGAIN = "The payer answered again"


class FileRefused(Exception):
    """A file that cannot be taken; the message says why in plain words."""


@dataclass
class Counts:
    taken: int = 0
    refused: int = 0
    items: int = 0
    errors: int = 0
    case_ids: list[str] = field(default_factory=list)


def check_letter(name: str, data: bytes) -> None:
    """Raise FileRefused unless `docs/read.py` can read this file's type and size."""
    ext = docs_read._extension(name)
    if ext == ".txt":
        if not data:
            raise FileRefused("The file is empty.")
        if len(data) > docs_read.TEXT_LIMIT:
            raise FileRefused("The text file is over 1 MB.")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise FileRefused("The text file is not UTF-8.") from None
        return
    if ext not in docs_read._BINARY:
        raise FileRefused("Only .txt, .pdf, .jpg, .jpeg and .png files can be read.")
    _media, magic, limit = docs_read._BINARY[ext]
    if not data:
        raise FileRefused("The file is empty.")
    if len(data) > limit:
        raise FileRefused(f"The file is over {limit // docs_read.MB} MB.")
    if not data.startswith(magic):
        raise FileRefused(f"The content is not a {ext[1:]} file.")


def _money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def _payer_key(payer: str) -> str:
    return "".join(payer.split()).casefold()


class Arrivals:
    def __init__(self, home: Path, queue: Queue | None = None, store: Store | None = None):
        self.home = Path(home)
        self.inbox = self.home / "inbox"
        self.queue = queue or Queue(self.home)
        self.store = store or Store(self.home)
        self._seen: dict[Path, tuple[int, int]] = {}
        self._errors: dict[Path, int] = {}
        for name in FOLDERS:
            folder = self.inbox / name
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    # --- one pass -------------------------------------------------------

    def run_pass(self) -> Counts:
        """Look at both folders once; take each file that looked the same in the pass before."""
        counts = Counts()
        for folder, kind in (("835", self._take_835), ("letters", self._take_letter)):
            try:
                entries = sorted(os.scandir(self.inbox / folder), key=lambda e: e.name)
            except OSError:
                counts.errors += 1
                continue
            present = set()
            for entry in entries:
                path = Path(entry.path)
                present.add(path)
                try:
                    self._one(path, kind, counts)
                except FILE_ERRORS:  # one file's own fault stops no other file
                    counts.errors += 1
                    self._failed(path, counts)
            for gone in [p for p in self._seen if p.parent.name == folder and p not in present]:
                del self._seen[gone]
        return counts

    def _one(self, path: Path, kind, counts: Counts) -> None:
        if path.name.startswith("."):
            return
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return  # a link, a folder or a device is left alone and never followed
        sample = (info.st_size, info.st_mtime_ns)
        if self._seen.get(path) != sample:
            self._seen[path] = sample  # still being written, or new: wait for the next pass
            return
        data = self._read(path, sample)
        if data is None:
            return
        try:
            kind(path, data, counts)
        except FileRefused as why:
            self._refuse(path, str(why))
            counts.refused += 1
        else:
            self._finish(path)
            counts.taken += 1

    def _failed(self, path: Path, counts: Counts) -> None:
        self._errors[path] = self._errors.get(path, 0) + 1
        if self._errors[path] >= MAX_FILE_ERRORS:
            try:
                self._refuse(path, f"It could not be stored after {MAX_FILE_ERRORS} tries.")
                counts.refused += 1
            except OSError:
                pass

    def _read(self, path: Path, sample: tuple[int, int]) -> bytes | None:
        """The file's bytes, or None when it is not what was sampled (it changed or is a link)."""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or (info.st_size, info.st_mtime_ns) != sample:
                self._seen.pop(path, None)
                return None
            limit = max(era_parse.MAX_BYTES, LETTER_LIMIT) + 1
            return handle.read(min(info.st_size, limit))

    # --- moving files ---------------------------------------------------

    def _target(self, folder: str, name: str) -> Path:
        if len(name.encode()) > MAX_NAME_BYTES:
            name = hashlib.sha256(name.encode()).hexdigest()[:16] + os.path.splitext(name)[1][:20]
        for number in range(1, MAX_NAME_TRIES + 1):
            target = self.inbox / folder / (name if number == 1 else f"{number}-{name}")
            reason = Path(f"{target}.reason.txt")
            taken = (target, reason)
            if not any(p.exists() or p.is_symlink() for p in taken):
                return target
        # Every name tried is taken (the writer of the folder can see to that): a random one.
        return self.inbox / folder / (uuid.uuid4().hex + os.path.splitext(name)[1][:20])

    def _finish(self, path: Path) -> None:
        os.replace(path, self._target("done", path.name))
        self._forget(path)

    def _refuse(self, path: Path, why: str) -> None:
        target = self._target("refused", path.name)
        reason = Path(f"{target}.reason.txt")
        text = f"This file was not taken.\n\n{why}\nPut the file back in the folder to try again.\n"
        write_atomic(reason, text.encode(), 0o600)
        os.replace(path, target)
        self._forget(path)

    def _forget(self, path: Path) -> None:
        self._seen.pop(path, None)
        self._errors.pop(path, None)

    # --- the journal ----------------------------------------------------

    def _journal(self) -> dict:
        try:
            data = json.loads((self.inbox / JOURNAL).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _begin(self, sha: str) -> tuple[dict, bool]:
        """The journal of this file's take, and whether an earlier take of it was stopped."""
        found = self._journal()
        if found.get("sha") == sha:
            return found, True
        fresh = {"sha": sha, "case_id": None}
        write_atomic(self.inbox / JOURNAL, json.dumps(fresh).encode(), 0o600)
        return fresh, False

    def _note_case(self, journal: dict, case_id: str) -> None:
        journal["case_id"] = case_id
        write_atomic(self.inbox / JOURNAL, json.dumps(journal).encode(), 0o600)

    def _end(self, sha: str) -> None:
        self.queue.mark_file(sha, "inbox")
        try:
            (self.inbox / JOURNAL).unlink()
        except OSError:
            pass

    # --- an 835 file ----------------------------------------------------

    def _take_835(self, path: Path, data: bytes, counts: Counts) -> None:
        if len(data) > era_parse.MAX_BYTES:
            raise FileRefused("The file is over 20 MB.")
        sha = hashlib.sha256(data).hexdigest()
        if self.queue.seen_file(sha):
            return
        try:
            claims = era_parse.parse(data)
        except EraRefused as error:
            raise FileRefused(f"The file is not a well-formed 835: {error}.") from None
        _journal, resumed = self._begin(sha)
        for claim in claims:
            denial = triage(claim)
            if denial is None:
                continue
            counts.items += self._denial(denial, silent=resumed, counts=counts)
        self._end(sha)

    def _same_claim(self, denial) -> list[Item]:
        claim = denial.claim
        number = claim.payer_claim_number or claim.clinic_claim_number
        found = []
        for item in self.queue.find_claim(number, claim.member_name):
            if item.source != "835" or _payer_key(item.payer) != _payer_key(claim.payer):
                continue
            if claim.payer_claim_number:
                same = claim_key(item.claim_number) == claim_key(claim.payer_claim_number)
            else:
                same = not item.claim_number and claim_key(item.other_claim_number) == claim_key(
                    claim.clinic_claim_number
                )
            if same:
                found.append(item)
        return found

    def _denial(self, denial, silent: bool, counts: Counts) -> int:
        """Store one denied claim; 1 when it made an item, 0 when it only changed one."""
        claim = denial.claim
        known = self._same_claim(denial)
        if known:
            if not silent:
                self._answered_again(known[0], denial)
            return 0
        number = claim.payer_claim_number or claim.clinic_claim_number
        others = [
            i
            for i in self.queue.find_claim(number, claim.member_name)
            if i.source != "835"
            and i.state != CLOSED
            and same_member(i.member_name, claim.member_name)
            and same_payer(i.payer, claim.payer)
        ]
        if len(others) == 1:
            self._into(others[0], denial)
            return 0
        route = WAITING_LETTER if denial.route == "agent" else STAFF
        case_id = self.store.open_case(
            {
                "member_name": claim.member_name,
                "plan_name": claim.payer,
                "claim_number": claim.payer_claim_number or claim.clinic_claim_number,
            }
        )
        added = self.queue.add(
            Item(
                case_id,
                route,
                source="835",
                payer=claim.payer,
                claim_number=claim.payer_claim_number,
                other_claim_number=claim.clinic_claim_number,
                member_name=claim.member_name,
                amount_cents=denial.denied_cents,
                note=denial.meaning,
            )
        )
        if not added:
            return 0
        counts.case_ids.append(case_id)
        return 1

    def _answered_again(self, item: Item, denial) -> None:
        if item.amount_cents == denial.denied_cents and item.note == denial.meaning:
            return
        note = (
            f"{ANSWERED_AGAIN}: {_money(denial.denied_cents)} denied, code "
            f"{denial.reason_code}. {denial.meaning}"
        )
        if item.note != note:
            self.queue.set(item.case_id, note=note)

    def _into(self, item: Item, denial) -> None:
        """The 835 came after its letter: that item takes the amount and the other claim number."""
        if item.state == APPROVED:
            self.queue.set(item.case_id, note=f"An 835 for this claim arrived: {denial.meaning}")
            return
        changes = {"amount_cents": denial.denied_cents}
        if denial.claim.clinic_claim_number:
            changes["other_claim_number"] = denial.claim.clinic_claim_number
        self.queue.set(item.case_id, **changes)

    # --- a letter -------------------------------------------------------

    def _take_letter(self, path: Path, data: bytes, counts: Counts) -> None:
        name = path.name
        try:
            name = Store.clean_name(name)
        except Refused as error:
            raise FileRefused(str(error)) from None
        if len(data) > LETTER_LIMIT:
            raise FileRefused("The file is too large to read.")
        check_letter(name, data)
        sha = hashlib.sha256(data).hexdigest()
        if self.queue.seen_file(sha):
            return
        journal, _resumed = self._begin(sha)
        case_id = journal.get("case_id")
        if not (isinstance(case_id, str) and self.store.case(case_id) is not None):
            case_id = self.store.open_case({})
            self.store.add_document(case_id, name, data)
            self._note_case(journal, case_id)
        if self.queue.add(Item(case_id, ARRIVED, source="letter")):
            counts.items += 1
            counts.case_ids.append(case_id)
        self._end(sha)
