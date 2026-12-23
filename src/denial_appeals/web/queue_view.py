"""What the queue pages show: tabs, words, numbers, the CSV, and the items of cases made by hand.

Case files are read here by `reconcile` (the letter's approval) for each item a page or the CSV
shows, by `letter_ready` and `probability_of` under it, and by `adopt` and `item_for_case` when
the app starts. `adopt_new`, run by each queue page and CSV, lists the folder names and reads
only the folders that have no item yet. The queue pages never read a case's documents.
"""

import csv
import io
import itertools
import json
import math
import re
import sqlite3
from datetime import date, datetime

from denial_appeals.queue import db
from denial_appeals.queue.db import Item, Queue
from denial_appeals.web import approve
from denial_appeals.web.store import Store, valid_id

PAGE_SIZE = 50
CSV_CHUNK = 500
CSV_MAX_ITEMS = 20_000  # a tab with more is refused (413) and says so, never cut short
URGENT_DAYS = db.URGENT_DAYS
NOT_KNOWN = "not known"

STATE_WORDS = {
    db.WAITING_LETTER: "Waiting for the letter",
    db.ARRIVED: "Arrived",
    db.MATCHED: "Matched",
    db.JUDGED: "Judged",
    db.REVIEW: "To review",
    db.NOT_ADVISED: "Low chance: you decide",
    db.NEEDS_PERSON: "Needs a person",
    db.STAFF: "For billing staff",
    db.APPROVED: "Approved",
    db.CLOSED: "Closed",
}

# (key used in links, label, states)
TABS = (
    ("review", "To review", (db.REVIEW,)),
    ("needs_person", "Needs a person", (db.NEEDS_PERSON,)),
    ("preparing", "In preparation", (db.ARRIVED, db.MATCHED, db.JUDGED)),
    ("waiting_letter", "Waiting for the letter", (db.WAITING_LETTER,)),
    ("staff", "For billing staff", (db.STAFF,)),
    ("not_advised", "Low chance", (db.NOT_ADVISED,)),
    ("approved", "Approved", (db.APPROVED,)),
    ("closed", "Closed", (db.CLOSED,)),
)
TAB_STATES = {key: states for key, _, states in TABS}
DEFAULT_TAB = "review"


def _plain(name: str) -> str:
    """A tab's name without case, spaces or marks: "To review" and "to-review" are one."""
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


# Each tab answers to its key, its label and the names of its states, so a link or a person
# that names a tab another way still reaches it.
TAB_NAMES = {
    **{_plain(label): key for key, label, _ in TABS},
    **{_plain(state): key for key, _, states in TABS for state in states},
    **{_plain(key): key for key, _, _ in TABS},
    "in_preparation": "preparing",
    "preparation": "preparing",
    "billing_staff": "staff",
    "waiting": "waiting_letter",
    "to_review": "review",
}


def tab_key(name: object) -> str | None:
    """The key of the tab a name means, or None for a name no tab has."""
    if not isinstance(name, str):
        return None
    return TAB_NAMES.get(_plain(name))


OPEN_STATES = tuple(s for s in db.STATES if s not in (db.APPROVED, db.CLOSED))
# A letter that is ready makes an item approved, whatever it was before (never closed ones).
LETTERED_STATES = (db.REVIEW, db.NEEDS_PERSON, db.NOT_ADVISED, db.WAITING_LETTER, db.STAFF)
# These hold no letter unless a person wrote one by hand: a letter there means "review".
LETTER_HEAL = (db.NOT_ADVISED, db.WAITING_LETTER, db.STAFF)
# A letter written by hand moves an item from these to review.
HAND_LETTER_FROM = (db.NEEDS_PERSON, *LETTER_HEAL)

CSV_COLUMNS = [
    "case_id",
    "state",
    "member",
    "payer",
    "claim_number",
    "other_claim_number",
    "service",
    "amount",
    "deadline",
    "chance",
    "cost",
    "note",
]
CSV_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


class TooMany(Exception):
    """A tab holds more items than one CSV file may; the message is safe to show."""


def money(cents: int | None) -> str:
    if cents is None:
        return NOT_KNOWN
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) // 100:,}.{abs(cents) % 100:02d}"


def dollars(usd: float) -> str:
    return f"${usd:,.2f}"


def cost(usd: float) -> str:
    return f"${usd:.4f}"


def chance(probability: float | None) -> str:
    if probability is None:
        return NOT_KNOWN
    return f"{round(probability * 100)}%"


def days_left(deadline: date | None, today: date) -> str:
    if deadline is None:
        return "not found"
    days = (deadline - today).days
    if days == 0:
        return "due today"
    unit = "day" if abs(days) == 1 else "days"
    return f"{days} {unit} left" if days > 0 else f"{-days} {unit} past"


def groups(items: list[Item], today: date) -> list[tuple[str, list[Item]]]:
    """The items of a page under the heading of their turn, in the order `Queue.page` gives them."""

    def heading(item: Item) -> str:
        if item.deadline is None:
            return "No deadline found"
        days = (item.deadline - today).days
        if days < 0:
            return "Past the deadline"
        if days <= URGENT_DAYS:
            return f"Due in the next {URGENT_DAYS} days"
        return "Later, the most money likely to be won first"

    return [(name, list(own)) for name, own in itertools.groupby(items, heading)]


def safe_cell(value: object) -> str:
    """A cell a spreadsheet shows as text: a leading mark that makes a formula gets a quote."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(CSV_DANGEROUS) else text


def csv_text(items: list[Item]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for item in items:
        writer.writerow(
            safe_cell(v)
            for v in (
                item.case_id,
                item.state,
                item.member_name,
                item.payer,
                item.claim_number,
                item.other_claim_number,
                item.service,
                "" if item.amount_cents is None else f"{item.amount_cents / 100:.2f}",
                "" if item.deadline is None else item.deadline.isoformat(),
                "" if item.probability is None else item.probability,
                round(item.cost_usd, 10),
                item.note,
            )
        )
    return out.getvalue()


def every_item(queue: Queue, states, today: date) -> list[Item]:
    """All the items of the states, in the order of `Queue.page`, read a chunk at a time."""
    found: list[Item] = []
    for _ in range(CSV_MAX_ITEMS // CSV_CHUNK + 2):  # the chunks, one short read, the limit check
        if len(found) >= CSV_MAX_ITEMS:  # the limit: one more item means the file is refused
            if queue.page(states, today, len(found), 1):
                raise TooMany(
                    f"This tab holds more than {CSV_MAX_ITEMS} items: too many for one file."
                )
            return found
        chunk = queue.page(states, today, len(found), min(CSV_CHUNK, CSV_MAX_ITEMS - len(found)))
        found.extend(chunk)
        if not chunk:  # the end: no more items
            return found
    raise TooMany(f"This tab holds more than {CSV_MAX_ITEMS} items: too many for one file.")


def lease_is_live(queue: Queue, now: datetime) -> bool:
    until = queue.lease_until()
    if until is None:
        return False
    try:
        moment = datetime.fromisoformat(until)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)
    return moment > now


def letter_ready(store: Store, case_id: str) -> bool:
    """True only when the approval log says the letter as it is now was approved."""
    if store.read_file(case_id, "letter.txt") is None:
        return False
    try:
        status = approve.status(
            store.path(case_id, "letter.txt"), store.path(case_id, "approval.log")
        )
    except (approve.LogError, OSError):
        return False
    return status == approve.READY


def reconcile(store: Store, queue: Queue, item: Item) -> Item:
    """Put the item's state right with its letter: the letter's approval is the truth.

    An approved item whose letter is a draft goes back to review; a ready letter on an item
    that did not move (a stop between the log and the queue) moves it to approved.
    """
    if item.state != db.APPROVED and item.state not in LETTERED_STATES:
        return item
    try:
        if store.case(item.case_id) is None:  # no case folder: no letter to judge the item by
            return item
        ready = letter_ready(store, item.case_id)
        if item.state == db.APPROVED and not ready:
            queue.move(item.case_id, db.APPROVED, db.REVIEW)
        elif ready and item.state in LETTERED_STATES:
            queue.move(item.case_id, item.state, db.APPROVED)
        elif item.state in LETTER_HEAL and store.read_file(item.case_id, "letter.txt") is not None:
            queue.move(item.case_id, item.state, db.REVIEW)
        else:
            return item
    except (OSError, ValueError, sqlite3.Error):
        return item
    return queue.get(item.case_id) or item


def probability_of(store: Store, case_id: str) -> float | None:
    data = store.read_file(case_id, "recommendation.json")
    try:
        answer = json.loads(data) if data is not None else None
    except ValueError:
        return None
    value = answer.get("probability") if isinstance(answer, dict) else None
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def item_for_case(store: Store, case: dict, source: str = "hand") -> Item:
    """The item of a case folder that has none: its state follows the letter it holds."""
    case_id = case["id"]
    if letter_ready(store, case_id):
        state = db.APPROVED
    elif store.read_file(case_id, "letter.txt") is not None:
        state = db.REVIEW
    else:
        state = db.NEEDS_PERSON
    return Item(
        case_id=case_id,
        state=state,
        source=source,
        payer=str(case.get("plan_name") or ""),
        claim_number=str(case.get("claim_number") or ""),
        member_name=str(case.get("member_name") or ""),
        service=str(case.get("service") or ""),
        probability=probability_of(store, case_id),
    )


def _new_items(store: Store, names: list[str], known: frozenset[str]):
    """The items of the case folders in `names` that have none; one that cannot be read is
    left out and the others still get theirs."""
    for name in names:
        if name in known or not valid_id(name):
            continue
        case = store.case(name)
        if case is None:
            continue
        try:
            yield item_for_case(store, case)
        except ValueError:  # a case file the store refuses
            continue


def adopt_new(store: Store, queue: Queue) -> int:
    """Give each case folder that has no item one (source "hand"); the number added.

    Only the folder names are listed, and only a folder with no item has its files read, so
    a page of a large queue still reads at most its own cases. The items are added in one
    transaction, so a large home starts in a moment.
    """
    try:
        names = [p.name for p in store.cases_dir.iterdir()]
    except OSError:
        return 0
    return queue.add_many(_new_items(store, names, queue.case_ids()))


def adopt(store: Store, queue: Queue) -> int:
    """`adopt_new` at the app's start, where each case folder is looked at."""
    return adopt_new(store, queue)
