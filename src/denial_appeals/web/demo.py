"""The demo: invented cases, recorded answers, and one temporary copy of the cases per visitor.

Nothing here reads a key or builds a model client. A visitor is anyone on the internet, so a
copy is made only by a request that carries no known cookie, its number and age are limited,
and the oldest idle copy goes first. A new visitor who finds every copy in use, or waits
MAKE_WAIT_SECONDS for the copy being made before them, gets a 503 page and no copy.
"""

import asyncio
import contextvars
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from denial_appeals.queue.db import APPROVED, Item, Queue
from denial_appeals.web import approve
from denial_appeals.web.store import Store, valid_id

DEMO_ENV = "DENIAL_APPEALS_DEMO"
DEMO_DIR = Path(__file__).parents[3] / "examples" / "demo"
RECORDED = "recorded.json"
QUEUE = "queue.json"
# In the examples' files a date is a token; a copy turns it into the date of that day.
TODAY_TOKEN = "{today}"
DEADLINE_TOKEN = "{deadline}"
PREPARED = "The cases were prepared beforehand; nothing is being prepared now."
COOKIE = "demo_visitor"
LIFETIME_SECONDS = 60 * 60
MAX_COPIES = 200
BANNER = (
    "Demo: invented cases and recorded answers. No real patient data. Nothing is sent to a model."
)
# How long a new visitor waits for the one copy being made before them; then a 503 page.
MAKE_WAIT_SECONDS = 10
REFUSED_TITLE = "Closed in the demo"
REFUSED_TEXT = "The demo uses invented cases only: documents, new cases and settings are closed."
BUSY_TITLE = "The demo is busy"
BUSY_TEXT = "Too many visitors are using the demo right now. Try again in a minute."
NO_ANSWER = "This step has no recorded answer in the demo"
SENDER = {
    "sender_name": "Dr Invented Sender",
    "sender_role": "Pharmacist",
    "clinic_name": "Invented Example Clinic",
}
SESSION_COOKIE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
UNAVAILABLE_TEXT = "The demo could not make your copy of the cases. Try again in a minute."
CLOSED_PATHS = re.compile(r"^(/cases/new|/cases/[^/]+/(documents|fields|prepare)|/settings(/.*)?)$")

# What time it is, for the one-hour limit; a test replaces it.
clock = time.time


def wanted() -> bool:
    return os.environ.get(DEMO_ENV, "") == "1"


class NoRecordedAnswer(RuntimeError):
    """A request the demo has no answer for."""

    def __init__(self):
        super().__init__(NO_ANSWER)
        self.reason = NO_ANSWER


def request_key(request: dict) -> str:
    """The SHA-256 of the request's JSON, keys sorted."""
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode("utf-8")).hexdigest()


class RecordedClient:
    """Answers `messages.create(**request)` from `recorded.json`; raises on any other request."""

    def __init__(self, answers: dict | None = None, path: Path | None = None):
        if answers is None:
            answers = json.loads((path or DEMO_DIR / RECORDED).read_text(encoding="utf-8"))
        self.answers = answers
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **request):
        try:
            key = request_key(request)
        except (TypeError, ValueError):
            raise NoRecordedAnswer() from None
        if key not in self.answers:
            raise NoRecordedAnswer()
        text = json.dumps(self.answers[key])
        return SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)]
        )


_current: contextvars.ContextVar[Path | None] = contextvars.ContextVar("demo_home", default=None)


def current_home() -> Path:
    home = _current.get()
    if home is None:
        raise RuntimeError("no demo copy for this request")
    return home


class DemoStore(Store):
    """The store of the visitor whose request is being served."""

    def __init__(self):  # no fixed home
        pass

    @property
    def home(self) -> Path:  # type: ignore[override]
        return current_home()


def today() -> date:
    """The day the demo's dates count from; a test replaces it."""
    return date.today()


def _days(entry: dict) -> int | None:
    days = entry.get("deadline_days")
    if days is not None and (not isinstance(days, int) or isinstance(days, bool)):
        raise ValueError(f"deadline_days is a whole number or null: {days!r}")
    return days


def _dated(text: str, day: date, days: int | None) -> str:
    """The text with `{today}` and, when the case has a deadline, `{deadline}` as dates."""
    text = text.replace(TODAY_TOKEN, day.isoformat())
    if days is not None:
        text = text.replace(DEADLINE_TOKEN, (day + timedelta(days=days)).isoformat())
    return text


def _item(entry: dict, day: date) -> Item:
    fields = {k: v for k, v in entry.items() if k != "deadline_days"}
    days = _days(entry)
    deadline = None if days is None else day + timedelta(days=days)
    return Item(**fields, deadline=deadline)


def copy_cases(target: Path, source: Path | None = None, day: date | None = None) -> None:
    """One visitor's copy: each case folder of `source`, its dates, its queue and its approvals.

    The examples keep each case as a folder of `source` itself; the copy puts it under `cases/`,
    where the store looks for it. `queue.json` keeps each deadline as days from today: the
    copy turns them into dates, in the queue and in each case file that names them, so the
    letters still quote their documents. Each item is added with `Queue.add`; a letter of an
    approved item is approved in the copy's log, so its state is the letter's. With no
    `source`, the examples are read from DEMO_DIR as it is at the call.
    """
    source = DEMO_DIR if source is None else source
    entries = json.loads((source / QUEUE).read_text(encoding="utf-8"))
    day = day or today()
    cases = target / "cases"
    cases.mkdir(parents=True)
    days_of = {}
    for entry in entries:
        days_of[entry["case_id"]] = _days(entry)
    for folder in sorted(source.iterdir()):
        if not folder.is_dir() or not valid_id(folder.name):
            continue
        out = cases / folder.name
        shutil.copytree(folder, out)
        for path in sorted(out.rglob("*")):
            if path.is_file() and path.suffix in (".txt", ".json"):
                text = path.read_text(encoding="utf-8")
                dated = _dated(text, day, days_of.get(folder.name))
                if dated != text:
                    path.write_text(dated, encoding="utf-8")
        for doc in sorted((out / "documents").glob("*.txt")):
            (out / "text").mkdir(exist_ok=True)
            (out / "text" / f"{doc.name}.txt").write_bytes(doc.read_bytes())
    settings = target / "settings"
    settings.mkdir()
    (settings / "sender.json").write_text(json.dumps(SENDER), encoding="utf-8")
    queue = Queue(target)
    for entry in entries:
        item = _item(entry, day)
        if not (cases / item.case_id).is_dir() or not queue.add(item):
            raise ValueError(f"The queue cannot keep {item.case_id}")
        if item.state == APPROVED:
            letter = cases / item.case_id / "letter.txt"
            approve.approve(
                letter,
                cases / item.case_id / "approval.log",
                SENDER["sender_name"],
                approve.sha256(letter.read_bytes()),
            )


class Busy(RuntimeError):
    """Every one of the MAX_COPIES copies is serving a request: no new copy can be made now."""


# What a copy that cannot be made raises: a file, the queue file or queue.json is wrong.
COPY_ERRORS = (OSError, ValueError, TypeError, KeyError, sqlite3.Error, approve.LogError)


class CopyFailed(RuntimeError):
    """A copy could not be made (a file or the queue failed): nothing of it is left."""


@dataclass
class Copy:
    path: Path
    made: float
    users: int = 0


class Copies:
    """The visitors' copies in a temporary folder, by random cookie, oldest first.

    A copy that serves a request is never removed under it: when it expires or is the oldest,
    it leaves `items` (no request finds it again) and goes to `retiring`; when its last request
    ends it goes to `trash`, which `sweep` removes from disk. Every copy on disk or being made
    counts toward MAX_COPIES (`count`), so the folders never exceed it.

    `acquire` and `release` only change the bookkeeping and never wait on disk work, so they
    run on the event loop and a cancelled request cannot leave a copy held. `lock` is never
    held while a folder is copied or removed.
    """

    def __init__(self, source: Path | None = None, today=None):
        self.source = source  # None means DEMO_DIR, read at each copy
        self.day_of = today  # the day to count from; None means demo.today, read at each copy
        self.root = Path(tempfile.mkdtemp(prefix="denial-appeals-demo-"))
        self.items: OrderedDict[str, Copy] = OrderedDict()
        self.retiring: list[Copy] = []
        self.trash: list[Copy] = []
        self.reserved = 0
        self.lock = threading.Lock()

    def _count(self) -> int:
        return len(self.items) + len(self.retiring) + len(self.trash) + self.reserved

    def count(self) -> int:
        """The copies on disk or being made: never more than MAX_COPIES."""
        with self.lock:
            return self._count()

    def _retire(self, token: str) -> None:
        copy = self.items.pop(token)
        (self.retiring if copy.users else self.trash).append(copy)

    def _expire(self) -> None:
        now = clock()
        for token in [t for t, c in self.items.items() if now - c.made >= LIFETIME_SECONDS]:
            self._retire(token)

    def acquire(self, token: str | None) -> Copy | None:
        """The live copy of this cookie, held for one request (release it), or None."""
        with self.lock:
            self._expire()
            copy = self.items.get(token) if token else None
            if copy is not None:
                copy.users += 1
        return copy

    def release(self, copy: Copy) -> None:
        with self.lock:
            copy.users -= 1
            if copy.users == 0 and copy in self.retiring:
                self.retiring.remove(copy)
                self.trash.append(copy)

    def sweep(self) -> None:
        """Remove the folders of the copies no request uses any more (disk work)."""
        with self.lock:
            self._expire()
            doomed = list(self.trash)
        for copy in doomed:
            shutil.rmtree(copy.path, ignore_errors=True)
        with self.lock:
            self.trash = [c for c in self.trash if c not in doomed]

    def make(self) -> str:
        """The cookie of a new idle copy (acquire it to use it); Busy when every copy is in use."""
        self.sweep()
        with self.lock:
            # The trash is removed by the sweep below, before the new folder is made.
            while self._count() - len(self.trash) >= MAX_COPIES:
                idle = next((t for t, c in self.items.items() if c.users == 0), None)
                if idle is None:
                    break
                self._retire(idle)
            full = self._count() - len(self.trash) >= MAX_COPIES
            if not full:
                self.reserved += 1
        self.sweep()
        if full:
            raise Busy()
        path = None
        try:
            path = Path(tempfile.mkdtemp(dir=self.root, prefix="copy-"))
            if self.day_of is None:
                copy_cases(path, self.source)
            else:
                copy_cases(path, self.source, self.day_of())
        except BaseException:
            if path is not None:
                shutil.rmtree(path, ignore_errors=True)
            with self.lock:
                self.reserved -= 1
            raise
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.reserved -= 1
            self.items[token] = Copy(path, clock())
        return token

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _cookie(headers) -> str | None:
    for key, value in headers:
        if key.lower() == b"cookie":
            for part in value.decode("latin-1").split(";"):
                name, _, text = part.strip().partition("=")
                if name == COOKIE and SESSION_COOKIE.fullmatch(text):
                    return text
    return None


class Visitors:
    """ASGI layer: closes the routes the demo refuses and gives each request its visitor's copy."""

    def __init__(self, app, copies: Copies, refuse):
        self.app = app
        self.copies = copies
        self.refuse = refuse
        # One new copy is made at a time; a visitor with a copy never waits on it.
        self.making = asyncio.Lock()

    async def _busy(self, scope, receive, send, text=BUSY_TEXT):
        page = self.refuse(scope, title=BUSY_TITLE, text=text, status=503)
        await page(scope, receive, send)

    async def _new_copy(self) -> tuple[str, Copy] | None:
        """A new copy, or None when the wait for the one being made or a free slot runs out."""
        try:
            await asyncio.wait_for(self.making.acquire(), MAKE_WAIT_SECONDS)
        except TimeoutError:
            return None
        try:
            # Copying folders is disk work: it runs in a worker thread, not on the event loop.
            token = await asyncio.to_thread(self.copies.make)
        except Busy:
            return None
        except COPY_ERRORS:
            # The copy is already removed and its slot freed (`make`); the visitor gets a 503.
            raise CopyFailed() from None
        finally:
            self.making.release()
        # Held here, on the event loop: a request cancelled during the copy leaves it idle, so
        # the one-hour and MAX_COPIES limits still remove it.
        copy = self.copies.acquire(token)
        return None if copy is None else (token, copy)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if CLOSED_PATHS.fullmatch(scope["path"]):
            await self.refuse(scope)(scope, receive, send)
            return
        # A known cookie finds its copy without waiting on the copy being made for someone else.
        new = None
        copy = self.copies.acquire(_cookie(scope["headers"]))
        if copy is None:
            try:
                made_copy = await self._new_copy()
            except CopyFailed:
                await self._busy(scope, receive, send, UNAVAILABLE_TEXT)
                return
            if made_copy is None:
                await self._busy(scope, receive, send)
                return
            new, copy = made_copy
        try:
            await self._serve(scope, receive, send, copy.path, new)
        finally:
            self.copies.release(copy)
        # The response is sent; copies expired or ended meanwhile are removed from disk now.
        if self.copies.trash:
            await asyncio.to_thread(self.copies.sweep)

    async def _serve(self, scope, receive, send, home: Path, new: str | None):
        made = new is not None

        async def with_cookie(message):
            if made and message["type"] == "http.response.start":
                value = (
                    f"{COOKIE}={new}; Path=/; HttpOnly; SameSite=Lax; Max-Age={LIFETIME_SECONDS}"
                )
                message = {
                    **message,
                    "headers": [*message.get("headers", []), (b"set-cookie", value.encode())],
                }
            await send(message)

        marker = _current.set(home)
        try:
            await self.app(scope, receive, with_cookie)
        finally:
            _current.reset(marker)
