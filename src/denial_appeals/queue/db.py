"""Every denial is one item with one state, kept in `home/queue.db` (standard library only).

Each call opens its own connection, so threads and the two processes (the pages and the
worker) share the file through SQLite's locks; WAL mode and a busy timeout make them wait for
each other. Each change is one transaction: a failed one leaves the item as it was.
"""

import os
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from pathlib import Path

from denial_appeals.web.store import valid_id

WAITING_LETTER = "waiting_letter"
ARRIVED = "arrived"
MATCHED = "matched"
JUDGED = "judged"
REVIEW = "review"
NOT_ADVISED = "not_advised"
NEEDS_PERSON = "needs_person"
STAFF = "staff"
APPROVED = "approved"
CLOSED = "closed"
STATES = (
    WAITING_LETTER,
    ARRIVED,
    MATCHED,
    JUDGED,
    REVIEW,
    NOT_ADVISED,
    NEEDS_PERSON,
    STAFF,
    APPROVED,
    CLOSED,
)
SOURCES = ("835", "letter", "hand")
URGENT_DAYS = 14
BUSY_TIMEOUT_SECONDS = 30
DB_NAME = "queue.db"
DB_MODE = 0o600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    case_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    source TEXT NOT NULL,
    payer TEXT NOT NULL,
    claim_number TEXT NOT NULL,
    other_claim_number TEXT NOT NULL,
    claim_key TEXT NOT NULL,
    other_claim_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    service TEXT NOT NULL,
    amount_cents INTEGER,
    deadline TEXT,
    probability REAL,
    note TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_state ON items (state);
CREATE INDEX IF NOT EXISTS items_claim ON items (claim_key);
CREATE INDEX IF NOT EXISTS items_other_claim ON items (other_claim_key);
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS spend_day ON spend (day);
CREATE TABLE IF NOT EXISTS files (
    sha256 TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lease (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    holder TEXT NOT NULL,
    until TEXT NOT NULL
);
"""

_COLUMNS = (
    "case_id",
    "state",
    "source",
    "payer",
    "claim_number",
    "other_claim_number",
    "member_name",
    "service",
    "amount_cents",
    "deadline",
    "probability",
    "note",
    "attempts",
    "cost_usd",
    "created",
    "updated",
)
_CHANGEABLE = tuple(c for c in _COLUMNS if c not in ("case_id", "created", "updated"))
_SELECT = ", ".join(_COLUMNS)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Item:
    case_id: str
    state: str
    source: str = "hand"
    payer: str = ""
    claim_number: str = ""
    other_claim_number: str = ""
    member_name: str = ""
    service: str = ""
    amount_cents: int | None = None
    deadline: date | None = None
    probability: float | None = None
    note: str = ""
    attempts: int = 0
    cost_usd: float = 0.0
    created: str = ""
    updated: str = ""


def _moment(value: object) -> datetime:
    """A time as an aware UTC datetime, from a datetime, ISO text or epoch seconds."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        moment = datetime.fromisoformat(value)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        moment = datetime.fromtimestamp(value, UTC)
    else:
        raise TypeError(f"Not a time: {value!r}")
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def claim_key(number: str) -> str:
    """A claim number as letters and digits only, in upper case."""
    return re.sub(r"[^A-Za-z0-9]", "", number or "").upper()


def last_name(member_name: str) -> str:
    """The part before a comma when there is one, else the last word; without case."""
    text = (member_name or "").strip()
    if "," in text:
        text = text.split(",", 1)[0]
    words = text.split()
    return words[-1].casefold() if words else ""


def _check_state(state: object) -> None:
    if state not in STATES:
        raise ValueError(f"Unknown state: {state!r}")


def _check_id(case_id: object) -> None:
    if not valid_id(case_id):
        raise ValueError(f"Not a case id: {case_id!r}")


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)


def _check_value(name: str, value: object) -> object:
    """One field's value as the column keeps it; a value of the wrong kind is a ValueError."""
    if name == "state":
        _check_state(value)
    elif name == "source":
        if value not in SOURCES:
            raise ValueError(f"Unknown source: {value!r}")
    elif name == "deadline":
        if value is None:
            return None
        if not isinstance(value, date) or isinstance(value, datetime):
            raise ValueError(f"The deadline is a date or None: {value!r}")
        return value.isoformat()
    elif name == "amount_cents":
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError(f"The amount is whole cents or None: {value!r}")
    elif name == "probability":
        if value is not None and not _is_number(value):
            raise ValueError(f"The probability is a number or None: {value!r}")
    elif name in ("attempts", "cost_usd"):
        if not _is_number(value):
            raise ValueError(f"The {name} is a number: {value!r}")
    elif not isinstance(value, str):
        raise ValueError(f"The {name} is text: {value!r}")
    return value


def _check_changes(changes: dict) -> dict:
    """The changes as column values; an unknown name, state or kind of value is a ValueError."""
    values = {}
    for name, value in changes.items():
        if name not in _CHANGEABLE:
            raise ValueError(f"Unknown field: {name!r}")
        values[name] = _check_value(name, value)
    if "claim_number" in values:
        values["claim_key"] = claim_key(str(values["claim_number"]))
    if "other_claim_number" in values:
        values["other_claim_key"] = claim_key(str(values["other_claim_number"]))
    return values


def _item(row: sqlite3.Row | tuple) -> Item:
    data = dict(zip(_COLUMNS, row, strict=True))
    if data["deadline"] is not None:
        data["deadline"] = date.fromisoformat(data["deadline"])
    return Item(**data)


class Queue:
    def __init__(self, home: Path):
        self.path = Path(home) / DB_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, DB_MODE)
            os.close(fd)
        os.chmod(self.path, DB_MODE)
        con = self._connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_SCHEMA)
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_SECONDS * 1000}")
        return con

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction; rolled back when the body raises."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()

    def _read(self, sql: str, args: Iterable = ()) -> list[tuple]:
        con = self._connect()
        try:
            return con.execute(sql, tuple(args)).fetchall()
        finally:
            con.close()

    @staticmethod
    def _new_values(item: Item) -> dict:
        """The columns of a new item; a ValueError when the queue cannot keep it."""
        _check_id(item.case_id)
        now = _now()
        values = {"case_id": item.case_id}
        values.update(_check_changes({c: getattr(item, c) for c in _CHANGEABLE}))
        values["created"] = _check_value("created", item.created) or now
        values["updated"] = _check_value("updated", item.updated) or now
        return values

    @staticmethod
    def _insert(con: sqlite3.Connection, values: dict) -> bool:
        names = ", ".join(values)
        marks = ", ".join(":" + n for n in values)
        cur = con.execute(f"INSERT OR IGNORE INTO items ({names}) VALUES ({marks})", values)
        return cur.rowcount == 1

    def add(self, item: Item) -> bool:
        values = self._new_values(item)
        with self._tx() as con:
            return self._insert(con, values)

    def add_many(self, items: Iterable[Item]) -> int:
        """Add the items in one transaction; the number added (an id already there is skipped).

        An item the queue cannot keep is skipped and the others are still added.
        """
        found = []
        for item in items:
            try:
                found.append(self._new_values(item))
            except ValueError:
                continue
        if not found:
            return 0
        with self._tx() as con:
            return sum(1 for values in found if self._insert(con, values))

    def get(self, case_id: str) -> Item | None:
        rows = self._read(f"SELECT {_SELECT} FROM items WHERE case_id = ?", (case_id,))
        return _item(rows[0]) if rows else None

    def _update(self, con: sqlite3.Connection, case_id: str, values: dict, state: str | None):
        values = dict(values, updated=_now())
        sets = ", ".join(f"{n} = :{n}" for n in values)
        where = "case_id = :case_id"
        args = dict(values, case_id=case_id)
        if state is not None:
            where += " AND state = :from_state"
            args["from_state"] = state
        cur = con.execute(f"UPDATE items SET {sets} WHERE {where}", args)
        return cur.rowcount == 1

    def move(self, case_id: str, from_state: str, to_state: str, **changes: object) -> bool:
        _check_id(case_id)
        _check_state(from_state)
        _check_state(to_state)
        if "state" in changes:
            raise ValueError("Unknown field: 'state'")
        values = _check_changes(changes)
        values["state"] = to_state
        with self._tx() as con:
            return self._update(con, case_id, values, from_state)

    def set(self, case_id: str, **changes: object) -> None:
        _check_id(case_id)
        values = _check_changes(changes)
        if not values:
            return
        with self._tx() as con:
            self._update(con, case_id, values, None)

    def in_state(self, state: str, limit: int) -> list[Item]:
        _check_state(state)
        rows = self._read(
            f"SELECT {_SELECT} FROM items WHERE state = ? ORDER BY created, case_id LIMIT ?",
            (state, limit),
        )
        return [_item(r) for r in rows]

    def page(self, states: Iterable[str], today: date, offset: int, limit: int) -> list[Item]:
        states = tuple(states)
        for state in states:
            _check_state(state)
        if not states:
            return []
        marks = ", ".join("?" for _ in states)
        cutoff = (today + timedelta(days=URGENT_DAYS)).isoformat()
        sql = (
            f"SELECT {_SELECT} FROM items WHERE state IN ({marks}) "
            "ORDER BY "
            "CASE WHEN deadline IS NULL THEN 1 WHEN deadline <= ? THEN 0 ELSE 2 END, "
            "CASE WHEN deadline IS NOT NULL AND deadline <= ? THEN deadline END, "
            "CASE WHEN deadline IS NOT NULL AND deadline > ? "
            "AND (amount_cents IS NULL OR probability IS NULL) THEN 1 ELSE 0 END, "
            "CASE WHEN deadline IS NOT NULL AND deadline > ? "
            "THEN -(amount_cents * probability) END, "
            "case_id LIMIT ? OFFSET ?"
        )
        args = (*states, cutoff, cutoff, cutoff, cutoff, limit, offset)
        return [_item(r) for r in self._read(sql, args)]

    def counts(self) -> dict[str, int]:
        found = dict.fromkeys(STATES, 0)
        for state, number in self._read("SELECT state, COUNT(*) FROM items GROUP BY state"):
            found[state] = number
        return found

    def at_stake_cents(self, states: Iterable[str]) -> int:
        states = tuple(states)
        for state in states:
            _check_state(state)
        if not states:
            return 0
        marks = ", ".join("?" for _ in states)
        rows = self._read(
            f"SELECT COALESCE(SUM(amount_cents), 0) FROM items WHERE state IN ({marks})",
            states,
        )
        return int(rows[0][0])

    def case_ids(self) -> frozenset[str]:
        """The case id of every item, whatever its state."""
        return frozenset(row[0] for row in self._read("SELECT case_id FROM items"))

    def due(self, states: Iterable[str], today: date, days: int) -> int:
        """How many items of these states have a deadline within `days` of today (or past)."""
        states = tuple(states)
        for state in states:
            _check_state(state)
        if not states:
            return 0
        marks = ", ".join("?" for _ in states)
        cutoff = (today + timedelta(days=days)).isoformat()
        rows = self._read(
            f"SELECT COUNT(*) FROM items WHERE state IN ({marks}) "
            "AND deadline IS NOT NULL AND deadline <= ?",
            (*states, cutoff),
        )
        return int(rows[0][0])

    def find_claim(self, number: str, member_name: str) -> list[Item]:
        key = claim_key(number)
        name = last_name(member_name)
        if not key or not name:
            return []
        rows = self._read(
            f"SELECT {_SELECT} FROM items WHERE claim_key = ? OR other_claim_key = ? "
            "ORDER BY created, case_id",
            (key, key),
        )
        return [i for i in map(_item, rows) if last_name(i.member_name) == name]

    def spend(
        self,
        case_id: str,
        day: object,
        model: str,
        input_tokens: int,
        output_tokens: int,
        usd: float,
    ) -> None:
        _check_id(case_id)
        day_text = day.isoformat() if isinstance(day, date) else str(day)
        with self._tx() as con:
            con.execute(
                "INSERT INTO spend (case_id, day, model, input_tokens, output_tokens, usd) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (case_id, day_text, model, input_tokens, output_tokens, usd),
            )
            con.execute(
                "UPDATE items SET cost_usd = cost_usd + ?, updated = ? WHERE case_id = ?",
                (usd, _now(), case_id),
            )

    def spent(self, day: object) -> float:
        day_text = day.isoformat() if isinstance(day, date) else str(day)
        rows = self._read("SELECT COALESCE(SUM(usd), 0.0) FROM spend WHERE day = ?", (day_text,))
        return float(rows[0][0])

    def seen_file(self, sha256: str) -> bool:
        return bool(self._read("SELECT 1 FROM files WHERE sha256 = ?", (sha256,)))

    def mark_file(self, sha256: str, name: str) -> None:
        with self._tx() as con:
            con.execute(
                "INSERT OR IGNORE INTO files (sha256, name, created) VALUES (?, ?, ?)",
                (sha256, name, _now()),
            )

    def lease(self, holder: str, now: object, seconds: float) -> bool:
        """Give `holder` the lease until now + seconds; refused while another holds it.

        `now` is a datetime (naive means UTC), ISO text or seconds since the epoch.
        """
        moment = _moment(now)
        with self._tx() as con:
            row = con.execute("SELECT holder, until FROM lease WHERE id = 1").fetchone()
            if row is not None and row[0] != holder and _moment(row[1]) > moment:
                return False
            until = (moment + timedelta(seconds=seconds)).isoformat()
            con.execute(
                "INSERT INTO lease (id, holder, until) VALUES (1, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET holder = excluded.holder, until = excluded.until",
                (holder, until),
            )
            return True

    def lease_until(self) -> str | None:
        rows = self._read("SELECT until FROM lease WHERE id = 1")
        return rows[0][0] if rows else None
