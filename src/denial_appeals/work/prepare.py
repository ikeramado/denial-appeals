"""Prepare each denial that has arrived, with no person acting.

An item moves one stage at a time, and each stage ends in files of the case and then one change
of state, so a restart finds the files and the state that say which stage comes next:

- `arrived`: read the documents, find the letter, fill the case, bring the clinic's notes;
- `matched`: judge, and store the recommendation;
- `judged`: draft the letter, and store it unless one is already there.

Preparing never approves or closes an item and never replaces a letter that exists.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from denial_appeals.docs.read import Refused as UnreadableDocument
from denial_appeals.ehr.age import age_range
from denial_appeals.ehr.fhir import EhrFailed, NoMatch
from denial_appeals.facts.extract import ExtractFailed
from denial_appeals.letters.fields import read_fields
from denial_appeals.llm.account import account_problem
from denial_appeals.llm.meter import Metered, NoPrice, NoUsage, OverLimit
from denial_appeals.queue.db import (
    APPROVED,
    ARRIVED,
    CLOSED,
    JUDGED,
    MATCHED,
    NEEDS_PERSON,
    NOT_ADVISED,
    REVIEW,
    WAITING_LETTER,
)
from denial_appeals.web import steps
from denial_appeals.web.store import FIELDS, MAX_FIELD_CHARS, Refused
from denial_appeals.work.claims import same_member, same_payer

MAX_ATTEMPTS = 3  # failures of one stage before the item goes to a person
MAX_NAME_TRIES = 1000  # names tried for a new document before the stage fails
MAX_PER_STATE = 1000  # items of one state taken by one call of `step`
STAGES = (ARRIVED, MATCHED, JUDGED)
ITEM_ERRORS = (OSError, LookupError, TypeError, ValueError, AttributeError)
EHR_PREFIX = "ehr_"
NO_MATCH_FILE = "no_match.json"  # written once, the first time no patient matched
TEXT_FIELDS = ("member_name", "plan_name", "claim_number", "service")
NEW_LETTER_NOTE = (
    "A new letter arrived for this claim and was added as a document. "
    "The letter drafted before was not changed: read the new one."
)


def _one_line(value: object) -> str:
    """A value a case field can hold, or '' when it is not one."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if "\n" in value or "\r" in value or "\x00" in value or len(value) > MAX_FIELD_CHARS:
        return ""
    return value


class _Counting:
    """A client that counts the calls made through it."""

    def __init__(self, client):
        self.calls = 0
        self._client = client
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.calls += 1
        return self._client.messages.create(**request)


def _facts_json(source: str, facts) -> bytes:
    """The letter's facts and the quotes they come from, as `letter_facts.json`."""

    def day(value):
        return value.isoformat() if value is not None else None

    data = {
        "document": source,
        "is_denial": facts.is_denial,
        "member_name": facts.member_name,
        "member_id": facts.member_id,
        "plan_name": facts.plan_name,
        "claim_number": facts.claim_number,
        "service": facts.service,
        "denial_reason": facts.denial_reason,
        "birth_date": day(facts.birth_date),
        "letter_date": day(facts.letter_date),
        "deadline": day(facts.deadline),
        "deadline_quote": facts.deadline_quote,
        "amount_cents": facts.amount_cents,
        "dropped": list(facts.dropped),
    }
    return json.dumps(data, indent=2).encode()


class Prepare:
    def __init__(self, store, queue, client, ehr, sender, limit_usd, today, at_once=8):
        """`sender` is the signing details or a function that gives them (None while unset);
        `today` is a function that gives the date; `ehr` may be None."""
        if at_once < 1:
            raise ValueError("at_once is at least 1")
        self.store = store
        self.queue = queue
        self.client = client
        self.ehr = ehr
        self.sender = sender
        self.limit_usd = limit_usd
        self.today = today
        self.at_once = at_once
        self.problem = None  # KEY or CREDIT once the API refused the account in a pass
        self.answered = False  # whether the API answered a call in a pass

    # --- one pass -------------------------------------------------------

    def step(self) -> int:
        """Move every item it can by one stage; the number that moved.

        A call of unknown cost (NoPrice, NoUsage) is a fault of the code: no new item starts, the
        running ones end, and the fault goes out of this call. When the API refuses the key or the
        account has no credit, `problem` says so: no new item starts, and no item loses an attempt.
        """
        self.problem = None
        self.answered = False
        items = []
        for state in STAGES:
            items.extend(self.queue.in_state(state, MAX_PER_STATE))
        if not items:
            return 0
        halt = threading.Event()
        faults: list[Exception] = []

        def one(item) -> int:
            if halt.is_set() or self.problem:
                return 0
            try:
                return self._stage(item)
            except (NoPrice, NoUsage) as error:
                faults.append(error)
                halt.set()
                return 0

        with ThreadPoolExecutor(max_workers=self.at_once) as pool:
            moved = sum(pool.map(one, items))
        if faults:
            raise faults[0]
        return moved

    def _stage(self, item) -> int:
        """One item's stage; a failure is counted on the item, never raised."""
        stage = {ARRIVED: self._arrived, MATCHED: self._matched, JUDGED: self._judged}[item.state]
        try:
            return stage(item)
        except OverLimit:
            return 0  # the day's limit: the item keeps its state and attempts
        except (NoPrice, NoUsage):
            raise
        except steps.StepFailed as error:
            return self._fail(item, str(error))
        except ExtractFailed as error:
            return self._fail(item, f"The letter could not be read: {error.reason}.")
        except EhrFailed as error:
            return self._fail(item, f"The record system did not answer well: {error}")
        except Refused as error:
            return self._fail(item, f"The files were not saved: {error}")
        except ITEM_ERRORS as error:  # one item's own fault stops no other item
            return self._fail(item, f"Preparing stopped by an error ({type(error).__name__}).")

    def _fail(self, item, reason: str) -> int:
        if self.problem:
            return 0  # the account's fault, not the item's: it keeps its state and attempts
        fresh = self.queue.get(item.case_id)
        if fresh is None or fresh.state != item.state:
            return 0
        attempts = fresh.attempts + 1
        if attempts < MAX_ATTEMPTS:
            self.queue.set(item.case_id, attempts=attempts)
            return 0
        note = f"Preparing failed {attempts} times: {reason} Try again, or handle it by hand."
        return int(
            self.queue.move(item.case_id, item.state, NEEDS_PERSON, attempts=attempts, note=note)
        )

    def _move(self, item, to: str, **changes) -> int:
        changes.setdefault("attempts", 0)
        return int(self.queue.move(item.case_id, item.state, to, **changes))

    def _person(self, item, note: str, **changes) -> int:
        return self._move(item, NEEDS_PERSON, note=note, **changes)

    def _client(self, case_id: str) -> Metered:
        def record(model, input_tokens, output_tokens, usd):
            self.queue.spend(case_id, self.today(), model, input_tokens, output_tokens, usd)

        def allowed():
            return self.queue.spent(self.today()) < self.limit_usd

        return Metered(
            SimpleNamespace(messages=SimpleNamespace(create=self._call)), record, allowed
        )

    def _call(self, **request):
        try:
            reply = self.client.messages.create(**request)
        except Exception as error:
            self.problem = account_problem(error) or self.problem
            raise
        self.answered = True
        return reply

    def _sender(self):
        return self.sender() if callable(self.sender) else self.sender

    # --- arrived --------------------------------------------------------

    def _keep_texts(self, case_id: str, texts: dict[str, str]) -> None:
        for name, text in texts.items():
            self.store.write_file(case_id, f"text/{name}.txt", text.encode("utf-8"))

    def _arrived(self, item) -> int:
        cid = item.case_id
        case = self.store.case(cid)
        if case is None:
            return self._person(item, "The case's files are missing. Add the case again.")
        client = self._client(cid)
        names = self.store.documents(cid)
        texts = self.store.texts(cid)
        new_texts: dict[str, str] = {}
        for name in names:
            if name in texts:
                continue
            data = self.store.read_file(cid, f"documents/{name}")
            if data is None:
                return self._person(
                    item, f"The document {name} cannot be opened. Add it again, then prepare."
                )
            counting = _Counting(client)
            try:
                new_texts[name] = steps.read(counting, name, data)
            except steps.StepFailed as error:
                # Only a refusal before any model call is final; a failed call is retried.
                if counting.calls or not isinstance(error.__context__, UnreadableDocument):
                    raise
                self._keep_texts(cid, new_texts)
                note = f"{error}. Replace the document with one that can be read."
                return self._person(item, note)
        all_texts = {**texts, **new_texts}

        facts = source = None
        for name in sorted(n for n in names if not n.startswith(EHR_PREFIX)):
            found = read_fields(client, all_texts[name])
            if found.is_denial:
                facts, source = found, name
                break
        if facts is None:
            self._keep_texts(cid, new_texts)
            return self._person(
                item,
                "None of the documents is a denial letter. Add the plan's denial letter, "
                "or close the item if there is none.",
            )

        values = {f: _one_line(case.get(f)) or _one_line(getattr(facts, f)) for f in TEXT_FIELDS}
        folded = self._fold(item, values, names, all_texts)
        if folded is not None:
            self._keep_texts(cid, new_texts)
            return folded
        item = self._join(item, values)
        age = _one_line(case.get("age_range"))
        notes: dict[str, str] = {}
        no_match = None
        birth = None
        if self.ehr is not None and values["member_name"]:
            try:
                patient = self.ehr.find(values["member_name"], facts.member_id, facts.birth_date)
            except NoMatch as error:
                no_match = str(error)
            else:
                notes = dict(self.ehr.documents(patient, self.today()).texts)
                birth = patient.birth_date
        if not age and no_match is None:
            birth = birth or facts.birth_date
            if birth is not None:
                try:
                    age = age_range(birth, self.today())
                except ValueError:
                    age = ""

        # Everything is known; now the files, then the one change of state.
        self._keep_texts(cid, new_texts)
        self.store.write_file(cid, "letter_facts.json", _facts_json(source, facts))
        fill = {f: values[f] for f in TEXT_FIELDS if values[f] and not case.get(f)}
        if age and not case.get("age_range"):
            fill["age_range"] = age
        if fill:
            self.store.set_fields(cid, fill)
        changes = self._columns(item, values, facts)
        added = self._added_by_hand(cid, names, source) if no_match is not None else []
        if added and age:
            changes["note"] = (
                f"The record system could not tell one patient: {no_match} "
                f"Prepared with what a person added by hand ({', '.join(added)}). "
                "Before you approve, check that it is this patient's."
            )
        elif no_match is not None:
            stop = {"reason": no_match, "documents": sorted(names)}
            self.store.create_file(cid, NO_MATCH_FILE, json.dumps(stop, indent=2).encode())
            note = (
                f"The record system could not tell one patient: {no_match} "
                "Correct the member's name on the case page, or add the clinic's notes and "
                "the age range by hand. Then prepare again."
            )
            return self._person(item, note, **changes)
        for name, text in notes.items():
            if name not in names:
                self.store.add_read_document(cid, name, text.encode("utf-8"), text)
        shown = dict(values, age_range=age)
        missing = [f for f in FIELDS if not shown[f]]
        if missing:
            note = (
                "Still empty after the letter and the record system were read: "
                f"{', '.join(missing)}. Type them on the case page, then prepare again."
            )
            if "age_range" in missing and self.ehr is None:
                note += " No record system is set up, so the age range was not looked up."
            return self._person(item, note, **changes)
        return self._move(item, MATCHED, **changes)

    def _added_by_hand(self, case_id: str, names: list[str], source: str) -> list[str]:
        """The documents added after the item first stopped because no patient matched.

        Only a person adds a document to an item that waits for one, so these are what a person
        vouches for. Empty when the item never stopped, or when its record cannot be read.
        """
        data = self.store.read_file(case_id, NO_MATCH_FILE)
        try:
            before = json.loads(data)["documents"] if data is not None else None
        except (ValueError, LookupError, TypeError):
            return []
        if not isinstance(before, list):
            return []
        return sorted(
            n for n in names if n not in before and n != source and not n.startswith(EHR_PREFIX)
        )

    def _same_claim(self, item, values: dict) -> list:
        """The other items of the letter's claim and member (never the item itself)."""
        found = self.queue.find_claim(values["claim_number"], values["member_name"])
        return [
            other
            for other in found
            if other.case_id != item.case_id
            and other.state != CLOSED
            and same_member(other.member_name, values["member_name"])
            and same_payer(other.payer, values["plan_name"])
        ]

    def _join(self, item, values: dict):
        """Join the letter to the one `waiting_letter` item of its claim; the item as it is after.

        The letter's item stays, with its own case: it takes the 835 item's amount and claim
        numbers, then the 835 item is closed. A stop between the two is put right by running
        the stage again, which finds the 835 item still waiting. With no such item, or two, the
        letter goes on alone.
        """
        waiting = [
            other
            for other in self._same_claim(item, values)
            if other.source == "835" and other.state == WAITING_LETTER
        ]
        if len(waiting) != 1:
            return item
        other = waiting[0]
        changes: dict = {"other_claim_number": other.other_claim_number}
        if other.amount_cents is not None:
            changes["amount_cents"] = other.amount_cents
        if other.claim_number:
            changes["claim_number"] = other.claim_number
        self.queue.set(item.case_id, **changes)
        self.queue.move(other.case_id, WAITING_LETTER, CLOSED, note=f"Joined with {item.case_id}")
        return self.queue.get(item.case_id) or item

    def _fold(self, item, values: dict, names: list[str], texts: dict[str, str]) -> int | None:
        """A new letter for an item whose letter is drafted or approved: add it as a document.

        The drafted letter is never touched; the item gets a note, and this item is closed.
        None when the claim has no such single item.
        """
        found = [
            other
            for other in self._same_claim(item, values)
            if other.source != "835" and other.state in (REVIEW, APPROVED)
        ]
        if len(found) != 1:
            return None
        target = found[0].case_id
        for name in names:
            data = self.store.read_file(item.case_id, f"documents/{name}")
            if name.startswith(EHR_PREFIX) or data is None or name not in texts:
                continue
            held = self.store.documents(target)
            if any(self.store.read_file(target, f"documents/{d}") == data for d in held):
                continue  # a stop and a start again: this document is already there
            stem, dot, ext = name.rpartition(".")
            unique = name
            for number in range(2, MAX_NAME_TRIES + 2):
                if unique not in held:
                    break
                unique = f"{stem}-{number}.{ext}" if dot else f"{name}-{number}"
            else:  # no free name: the stage fails, and after MAX_ATTEMPTS a person takes it
                raise ValueError("no free document name")
            self.store.add_read_document(target, unique, data, texts[name])
        self.queue.set(target, note=NEW_LETTER_NOTE)
        return self._move(item, CLOSED, note=f"Joined with {target}")

    @staticmethod
    def _columns(item, values: dict, facts) -> dict:
        """The item's own columns that are still empty, from the letter and the case."""
        changes = {}
        for column, key in (
            ("payer", "plan_name"),
            ("claim_number", "claim_number"),
            ("member_name", "member_name"),
            ("service", "service"),
        ):
            if not getattr(item, column) and values[key]:
                changes[column] = values[key]
        if item.amount_cents is None and facts.amount_cents is not None:
            changes["amount_cents"] = facts.amount_cents
        if item.deadline is None and facts.deadline is not None:
            changes["deadline"] = facts.deadline
        return changes

    # --- matched --------------------------------------------------------

    def _matched(self, item) -> int:
        cid = item.case_id
        case = self.store.case(cid)
        if case is None:
            return self._person(item, "The case's files are missing. Add the case again.")
        answer = steps.recommend(self._client(cid), case, self.store.texts(cid))
        self.store.write_file(cid, "recommendation.json", json.dumps(answer).encode())
        changes = {}
        probability = answer.get("probability")
        if isinstance(probability, int | float) and not isinstance(probability, bool):
            changes["probability"] = float(probability)
        if answer["answer"] == steps.APPEAL:
            return self._move(item, JUDGED, **changes)
        if answer["answer"] == steps.PERSON_DECIDES:
            note = (
                "Low chance: a person decides. Many real cases with a score this low were won, so "
                "read the case, then write the letter or close it."
            )
            return self._move(item, NOT_ADVISED, note=note, **changes)
        note = (
            "There is not enough information to judge. Add the documents the case lacks "
            "(for example the clinic's notes), then prepare again."
        )
        return self._person(item, note, **changes)

    # --- judged ---------------------------------------------------------

    def _judged(self, item) -> int:
        cid = item.case_id
        if self.store.read_file(cid, "letter.txt") is not None:
            return self._move(item, REVIEW)  # a letter that exists is never drafted again
        case = self.store.case(cid)
        if case is None:
            return self._person(item, "The case's files are missing. Add the case again.")
        sender = self._sender()
        if sender is None:
            return self._person(item, f"{steps.NO_SENDER} Then prepare the letter again.")
        drafted, text = steps.write_letter(self._client(cid), case, self.store.texts(cid), sender)
        if drafted.missing:
            named = "; ".join(f"{doc} ({why})" for doc, why in drafted.missing)
            return self._person(
                item,
                f"No letter was written: documents are missing: {named}. Add them, then prepare again.",
            )
        notes = steps.letter_notes(drafted)
        # A letter that appeared while this one was drafted stays as it is, and so does the
        # absence of this draft's notes: letter.json is written only beside the letter it belongs to.
        if self.store.create_file(cid, "letter.txt", text.encode("utf-8")):
            self.store.write_file(cid, "letter.json", json.dumps(notes).encode())
        return self._move(item, REVIEW)
