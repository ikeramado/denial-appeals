import ast
import json
import socket
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest

from denial_appeals.draft import write
from denial_appeals.ehr.fhir import Documents, EhrFailed, NoMatch, Patient
from denial_appeals.facts import extract
from denial_appeals.letters import fields
from denial_appeals.llm import meter
from denial_appeals.queue import db
from denial_appeals.queue.db import Item, Queue
from denial_appeals.web import approve
from denial_appeals.web.store import Store
from denial_appeals.work import prepare as prepare_module
from denial_appeals.work.prepare import Prepare

TODAY = date(2026, 12, 22)
LETTER_DATE = date(2026, 3, 5)
DENIAL = "Drug Zeta is not covered unless two preferred drugs were tried first."
LETTER = (
    "Acme Health Plan\nDate of this letter: March 5, 2026\n"
    "Member: Jane Roe  Member ID: A12345\nBirth date: March 3, 1980\n"
    "Claim number: C-998\n"
    f"We denied Drug Zeta. {DENIAL} You owe $1,234.50. "
    "You may appeal within 180 days of the date of this letter.\n"
)
NOTE = "The patient has plaque psoriasis. Drug Alpha was tried for 12 weeks without relief."
NOTE_NAME = "ehr_note_2026-06-01_1.txt"
SENDER = {"sender_name": "Dr Lee", "sender_role": "Physician", "clinic_name": "Main Clinic"}
STAGES = (db.ARRIVED, db.MATCHED, db.JUDGED)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("the tests of this card use no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def reply(data):
    block = NS(type="text", text=json.dumps(data))
    usage = NS(input_tokens=1000, output_tokens=100)
    return NS(stop_reason="end_turn", content=[block], usage=usage)


class Model:
    """A model that answers each kind of request, counts them and never reaches a network."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.running = 0
        self.peak = 0
        self.pause = 0.0
        self.fail = set()
        self.on_call = None
        self.fields_data = {
            "is_denial": True,
            "member_name": "Jane Roe",
            "member_id": "A12345",
            "plan_name": "Acme Health Plan",
            "claim_number": "C-998",
            "service": "Drug Zeta",
            "denial_reason": DENIAL,
            "birth_date": "March 3, 1980",
            "letter_date": "March 5, 2026",
            "amount_cents": "$1,234.50",
            "terms": [
                {
                    "quote": "within 180 days of the date of this letter",
                    "kind": "standard",
                    "starts": "letter_date",
                }
            ],
        }
        self.extract_data = {
            "requested_service": "Drug Zeta",
            "diagnosis": "plaque psoriasis",
            "history": [],
            "prior_treatments": [NOTE],
            "plan_denial_reason": DENIAL,
        }
        self.draft_data = {
            "claims": [
                {"text": "Drug Zeta is not covered.", "document_id": "denial.txt", "quote": DENIAL}
            ],
            "missing_documents": [],
            "recommended_documents": [{"document": "Pharmacy fill history", "needed_for": "dates"}],
        }
        self.messages = NS(create=self.create)

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def count(self, kind):
        return self.kinds().count(kind)

    def create(self, **request):
        kind = {
            fields.SYSTEM: "fields",
            extract.SYSTEM: "extract",
            write.SYSTEM: "draft",
        }[request["system"]]
        content = str(request["messages"][0]["content"])
        with self.lock:
            self.calls.append((kind, request))
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            if self.pause:
                time.sleep(self.pause)
            if self.on_call:
                self.on_call(kind, content)
            if kind in self.fail:
                raise RuntimeError(f"{kind} failed with secret-detail")
            data = {
                "fields": self.fields_data,
                "extract": self.extract_data,
                "draft": self.draft_data,
            }[kind]
            return reply(data)
        finally:
            with self.lock:
                self.running -= 1


class Ehr:
    def __init__(self):
        self.finds = []
        self.documents_of = []
        self.error = None
        self.documents_error = None
        self.texts = {NOTE_NAME: NOTE}
        self.birth = date(1980, 3, 3)

    def find(self, member_name, member_id, birth_date):
        self.finds.append((member_name, member_id, birth_date))
        if self.error:
            raise self.error
        return Patient("p1", member_name, self.birth)

    def documents(self, patient, today):
        self.documents_of.append(patient.id)
        if self.documents_error:
            raise self.documents_error
        return Documents(texts=dict(self.texts))


class Setup:
    def __init__(self, home, model=None, ehr="default", sender=SENDER, limit=100.0, at_once=8):
        self.home = home
        self.store = Store(home)
        self.queue = Queue(home)
        self.model = model or Model()
        self.ehr = Ehr() if ehr == "default" else ehr
        self.day = TODAY
        self.sender = sender
        self.limit = limit
        self.at_once = at_once
        self.make()

    def make(self, queue=None):
        self.prepare = Prepare(
            self.store,
            queue or self.queue,
            self.model,
            self.ehr,
            lambda: self.sender,
            self.limit,
            lambda: self.day,
            at_once=self.at_once,
        )

    def add(self, text=LETTER, state=db.ARRIVED, name="denial.txt", **case):
        case_id = self.store.open_case(case)
        if name:
            self.store.add_document(case_id, name, text.encode())
        self.queue.add(Item(case_id, state, source="letter"))
        return case_id

    def item(self, case_id):
        return self.queue.get(case_id)

    def to_state(self, case_id, state):
        for _ in range(3):
            if self.item(case_id).state == state:
                return
            self.prepare.step()
        assert self.item(case_id).state == state


def file_of(setup, case_id, relative):
    return setup.store.read_file(case_id, relative)


# --- criterion 1 --------------------------------------------------------


def test_one_item_goes_from_arrived_to_review_in_three_steps(tmp_path, monkeypatch):
    for name in ("approve", "edited", "status", "approved_bytes"):
        monkeypatch.setattr(approve, name, lambda *a, **k: pytest.fail("the approval was called"))
    s = Setup(tmp_path)
    case_id = s.add()
    assert s.prepare.step() == 1
    assert s.item(case_id).state == db.MATCHED
    case = s.store.case(case_id)
    assert case["member_name"] == "Jane Roe"
    assert case["plan_name"] == "Acme Health Plan"
    assert case["claim_number"] == "C-998"
    assert case["service"] == "Drug Zeta"
    assert case["age_range"] == "41 to 50"
    facts = json.loads(file_of(s, case_id, "letter_facts.json"))
    assert facts["claim_number"] == "C-998"
    assert facts["deadline"] == (LETTER_DATE + timedelta(days=180)).isoformat()
    assert "180 days" in facts["deadline_quote"]
    assert file_of(s, case_id, "text/denial.txt.txt").decode() == LETTER
    assert s.store.documents(case_id) == ["denial.txt", NOTE_NAME]
    assert file_of(s, case_id, f"text/{NOTE_NAME}.txt").decode() == NOTE

    assert s.prepare.step() == 1
    assert s.item(case_id).state == db.JUDGED
    answer = json.loads(file_of(s, case_id, "recommendation.json"))
    assert answer["answer"] == "appeal"

    assert s.prepare.step() == 1
    item = s.item(case_id)
    assert item.state == db.REVIEW
    assert json.loads(file_of(s, case_id, "letter.json"))["recommended"] == [
        ["Pharmacy fill history", "dates"]
    ]
    letter = file_of(s, case_id, "letter.txt").decode()
    assert "Jane Roe" in letter
    assert DENIAL in letter

    assert item.deadline == LETTER_DATE + timedelta(days=180)
    assert item.amount_cents == 123450
    assert item.claim_number == "C-998"
    assert item.member_name == "Jane Roe"
    assert item.payer == "Acme Health Plan"
    assert item.service == "Drug Zeta"
    assert item.probability == answer["probability"] > 0.8
    assert item.attempts == 0
    assert item.cost_usd == pytest.approx(s.queue.spent(TODAY))
    assert s.model.kinds() == ["fields", "extract", "draft"]
    assert item.cost_usd > 0
    assert s.prepare.step() == 0
    assert not list(tmp_path.rglob("approval.log"))


def test_a_field_a_person_typed_wins_over_the_letter(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add(member_name="Jane Q. Roe", service="Typed service")
    s.prepare.step()
    case = s.store.case(case_id)
    assert case["member_name"] == "Jane Q. Roe"
    assert case["service"] == "Typed service"
    assert case["claim_number"] == "C-998"
    assert s.ehr.finds[0][0] == "Jane Q. Roe"
    assert s.item(case_id).state == db.MATCHED


def test_the_judge_can_say_not_advised_or_not_enough_information(tmp_path):
    s = Setup(tmp_path)
    low = s.add()
    s.ehr.texts = {NOTE_NAME: "The patient has chronic back pain."}
    s.model.extract_data |= {"diagnosis": "chronic back pain", "prior_treatments": []}
    s.to_state(low, db.MATCHED)
    s.prepare.step()
    assert s.item(low).state == db.NOT_ADVISED
    assert 0 < s.item(low).probability < 0.5
    assert "Low chance: a person decides" in s.item(low).note
    assert file_of(s, low, "letter.txt") is None
    unsure = s.add()
    s.model.extract_data |= {"diagnosis": None}
    s.to_state(unsure, db.MATCHED)
    s.prepare.step()
    assert s.item(unsure).state == db.NEEDS_PERSON
    assert s.item(unsure).probability is None
    assert "not enough information" in s.item(unsure).note


# --- criterion 2 --------------------------------------------------------


def person(s, case_id, steps=1):
    for _ in range(steps):
        s.prepare.step()
    item = s.item(case_id)
    assert item.state == db.NEEDS_PERSON
    return item.note


def test_a_document_that_is_not_a_denial_needs_a_person(tmp_path):
    s = Setup(tmp_path)
    s.model.fields_data = dict(s.model.fields_data, is_denial=False)
    case_id = s.add()
    note = person(s, case_id)
    assert "None of the documents is a denial letter" in note
    assert "Add the plan's denial letter" in note
    assert s.ehr.finds == []


def test_no_match_needs_a_person_and_stores_no_notes(tmp_path):
    s = Setup(tmp_path)
    s.ehr.error = NoMatch("More than one patient has this name and birth date.")
    case_id = s.add()
    note = person(s, case_id)
    assert "More than one patient has this name and birth date." in note
    assert "Correct the member's name" in note
    assert s.store.documents(case_id) == ["denial.txt"]
    assert s.ehr.documents_of == []
    assert s.item(case_id).deadline is not None


def test_no_match_goes_on_with_the_notes_and_the_age_range_a_person_added(tmp_path):
    s = Setup(tmp_path)
    s.ehr.error = NoMatch("No patient has this member id.")
    case_id = s.add()
    person(s, case_id)

    # Only one of the two is not enough: the item comes back with the reason.
    s.store.set_fields(case_id, {"age_range": "41 to 50"})
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    assert "No patient has this member id." in person(s, case_id)

    s.store.add_read_document(case_id, "our_note.txt", NOTE.encode(), NOTE)
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    s.to_state(case_id, db.REVIEW)
    note = s.item(case_id).note  # whoever approves the letter still reads why, and what to check
    assert "No patient has this member id." in note
    assert "added by hand (our_note.txt)" in note
    assert "check that it is this patient's" in note
    assert s.store.documents(case_id) == ["denial.txt", "our_note.txt"]
    assert s.ehr.documents_of == []


def test_no_match_with_the_age_range_typed_after_the_document_goes_on(tmp_path):
    s = Setup(tmp_path)
    s.ehr.error = NoMatch("No patient has this member id.")
    case_id = s.add()
    person(s, case_id)
    s.store.add_read_document(case_id, "our_note.txt", NOTE.encode(), NOTE)
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    person(s, case_id)  # a second stop does not take the document as one that was there before
    s.store.set_fields(case_id, {"age_range": "41 to 50"})
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    s.prepare.step()
    assert s.item(case_id).state == db.MATCHED


@pytest.mark.parametrize("record", [None, b"not json", b"[]", b'{"documents": 3}'])
def test_no_match_with_two_documents_from_the_start_needs_a_person(tmp_path, record):
    s = Setup(tmp_path)
    s.ehr.error = NoMatch("No patient has this member id.")
    case_id = s.add(age_range="41 to 50")
    s.store.add_read_document(case_id, "other.txt", NOTE.encode(), NOTE)
    if record is not None:  # a record that cannot be read proves nothing
        s.store.write_file(case_id, "no_match.json", record)
    assert "No patient has this member id." in person(s, case_id)
    # Preparing again with nothing added stops again.
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    assert "No patient has this member id." in person(s, case_id)


def test_no_match_with_a_document_but_no_typed_age_range_still_needs_a_person(tmp_path):
    s = Setup(tmp_path)
    s.ehr.error = NoMatch("No patient has this member id.")
    case_id = s.add()
    person(s, case_id)
    s.store.add_read_document(case_id, "our_note.txt", NOTE.encode(), NOTE)
    assert s.queue.move(case_id, db.NEEDS_PERSON, db.ARRIVED)
    assert "No patient has this member id." in person(s, case_id)
    assert s.item(case_id).state == db.NEEDS_PERSON


def test_no_ehr_and_no_age_range_needs_a_person(tmp_path):
    s = Setup(tmp_path, ehr=None)
    s.model.fields_data = dict(s.model.fields_data, birth_date=None)
    case_id = s.add()
    note = person(s, case_id)
    assert "age_range" in note
    assert "No record system is set up" in note
    assert "plan_name" not in note


def test_no_ehr_still_prepares_when_the_age_range_is_typed(tmp_path):
    s = Setup(tmp_path, ehr=None)
    s.model.fields_data = dict(s.model.fields_data, birth_date=None)
    case_id = s.add(age_range="51 to 64")
    s.prepare.step()
    assert s.item(case_id).state == db.MATCHED
    assert s.store.case(case_id)["age_range"] == "51 to 64"


@pytest.mark.parametrize("name", ["member_name", "plan_name", "claim_number", "service"])
def test_each_field_still_empty_is_named(tmp_path, name):
    s = Setup(tmp_path)
    s.model.fields_data = dict(s.model.fields_data, **{name: None})
    case_id = s.add()
    note = person(s, case_id)
    assert f"empty after the letter and the record system were read: {name}." in note
    assert "Type them on the case page" in note
    for other in prepare_module.FIELDS:
        if other != name:
            assert other not in note


def test_every_field_still_empty_is_named_together(tmp_path):
    s = Setup(tmp_path, ehr=None)
    empty = dict.fromkeys(("member_name", "plan_name", "claim_number", "service", "birth_date"))
    s.model.fields_data = dict(s.model.fields_data, **empty)
    case_id = s.add()
    note = person(s, case_id)
    for name in prepare_module.FIELDS:
        assert name in note


def test_a_document_that_cannot_be_read_needs_a_person(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add(name="scan.xyz")
    note = person(s, case_id)
    assert "scan.xyz" in note
    assert "Replace the document" in note
    assert s.item(case_id).attempts == 0
    assert s.model.calls == []


def test_a_failed_model_call_on_a_pdf_is_counted_not_sent_to_a_person(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add(text="%PDF-1.4 scanned letter", name="scan.pdf")
    s.model.messages = NS(create=lambda **request: (_ for _ in ()).throw(RuntimeError("down")))
    assert s.prepare.step() == 0
    item = s.item(case_id)
    assert (item.state, item.attempts, item.note) == (db.ARRIVED, 1, "")
    s.prepare.step()
    s.prepare.step()
    item = s.item(case_id)
    assert item.state == db.NEEDS_PERSON
    assert item.attempts == 3


def test_missing_documents_need_a_person_and_are_named(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, db.JUDGED)
    s.model.draft_data = dict(
        s.model.draft_data,
        missing_documents=[{"document": "Prior authorization form", "needed_for": "the request"}],
    )
    note = person(s, case_id)
    assert "Prior authorization form (the request)" in note
    assert file_of(s, case_id, "letter.txt") is None
    assert file_of(s, case_id, "letter.json") is None


def test_no_sender_needs_a_person_before_any_call(tmp_path):
    s = Setup(tmp_path, sender=None)
    case_id = s.add()
    s.to_state(case_id, db.JUDGED)
    calls = len(s.model.calls)
    note = person(s, case_id)
    assert "Settings" in note
    assert len(s.model.calls) == calls
    assert file_of(s, case_id, "letter.txt") is None


# --- criterion 3 --------------------------------------------------------


def arrived_fails(s):
    s.model.fail = {"fields"}


def ehr_fails(s):
    s.ehr.documents_error = EhrFailed("The record system did not answer.")


def matched_fails(s):
    s.model.fail = {"extract"}


def judged_fails(s):
    s.model.fail = {"draft"}


FAILING = [
    (db.ARRIVED, arrived_fails, "The letter could not be read"),
    (db.ARRIVED, ehr_fails, "The record system did not answer"),
    (db.MATCHED, matched_fails, "No recommendation"),
    (db.JUDGED, judged_fails, "No letter"),
]


@pytest.mark.parametrize(("state", "fail", "reason"), FAILING)
def test_a_failing_step_counts_attempts_and_the_third_goes_to_a_person(
    tmp_path, state, fail, reason
):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, state)
    before = {
        r: file_of(s, case_id, r)
        for r in ("letter_facts.json", "recommendation.json", "letter.txt")
    }
    docs = s.store.documents(case_id)
    case = s.store.case(case_id)
    fail(s)
    for attempts in (1, 2):
        assert s.prepare.step() == 0
        item = s.item(case_id)
        assert (item.state, item.attempts, item.note) == (state, attempts, "")
    assert s.prepare.step() == 1
    item = s.item(case_id)
    assert item.state == db.NEEDS_PERSON
    assert item.attempts == 3
    assert reason in item.note
    if state != db.JUDGED:  # the drafter's own failure words are shown as they are
        assert "secret-detail" not in item.note
    after = {r: file_of(s, case_id, r) for r in before}
    assert after == before
    assert s.store.documents(case_id) == docs
    assert s.store.case(case_id) == case
    assert s.prepare.step() == 0


@pytest.mark.parametrize(("state", "fail", "reason"), FAILING)
def test_a_failed_stage_stores_nothing_of_that_stage(tmp_path, state, fail, reason):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, state)
    files = case_files(s)
    assert files
    fail(s)
    s.prepare.step()
    assert case_files(s) == files


def case_files(s):
    cases = s.home / "cases"
    return sorted(str(p.relative_to(cases)) for p in cases.rglob("*") if p.is_file())


@pytest.mark.parametrize(("state", "fail", "reason"), FAILING)
def test_a_stage_that_succeeds_sets_attempts_to_zero(tmp_path, state, fail, reason):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, state)
    fail(s)
    s.prepare.step()
    s.prepare.step()
    assert s.item(case_id).attempts == 2
    s.model.fail = set()
    s.ehr.documents_error = None
    assert s.prepare.step() == 1
    item = s.item(case_id)
    assert item.attempts == 0
    assert item.state != state


# --- criterion 4 --------------------------------------------------------


def test_no_call_starts_once_the_day_is_spent_and_work_goes_on_the_next_day(tmp_path):
    s = Setup(tmp_path, limit=0.01)
    ids = [s.add() for _ in range(2)]
    for case_id in ids:
        s.queue.set(case_id, attempts=1)
    s.queue.spend(ids[0], TODAY, "claude-sonnet-5-6", 1, 1, 0.01)
    assert s.prepare.step() == 0
    assert s.model.calls == []
    for case_id in ids:
        item = s.item(case_id)
        assert (item.state, item.attempts) == (db.ARRIVED, 1)
    s.day = TODAY + timedelta(days=1)
    assert s.prepare.step() == 2
    assert [s.item(c).state for c in ids] == [db.MATCHED, db.MATCHED]


def test_the_limit_is_passed_by_at_most_the_calls_already_running(tmp_path):
    s = Setup(tmp_path, limit=0.01, at_once=1)
    ids = [s.add() for _ in range(6)]
    moved = s.prepare.step()
    # each call costs 0.003: the fourth starts at 0.009 and ends at 0.012, the fifth never starts
    assert s.model.count("fields") == 4
    assert moved == 4
    assert s.queue.spent(TODAY) == pytest.approx(0.012)
    states = [s.item(c) for c in ids]
    assert [i.state for i in states] == [db.MATCHED] * 4 + [db.ARRIVED] * 2
    assert [i.attempts for i in states] == [0] * 6
    s.day = TODAY + timedelta(days=1)
    assert s.prepare.step() > 0


def test_a_call_of_unknown_cost_stops_the_program_with_every_item_as_it_was(tmp_path, monkeypatch):
    s = Setup(tmp_path)
    ids = [s.add() for _ in range(4)]
    monkeypatch.setattr(meter, "PRICES", {})
    with pytest.raises(meter.NoPrice):
        s.prepare.step()
    assert s.model.calls == []
    for case_id in ids:
        item = s.item(case_id)
        assert (item.state, item.attempts, item.cost_usd, item.note) == (db.ARRIVED, 0, 0.0, "")
        assert s.store.documents(case_id) == ["denial.txt"]
        assert file_of(s, case_id, "letter_facts.json") is None
    assert s.queue.spent(TODAY) == 0


# --- criterion 5 --------------------------------------------------------


def api_error(status, text="refused"):
    """The error the SDK raises for a reply with this status."""
    kind = {
        400: anthropic.BadRequestError,
        401: anthropic.AuthenticationError,
        403: anthropic.PermissionDeniedError,
        429: anthropic.RateLimitError,
        500: anthropic.InternalServerError,
    }.get(status, anthropic.APIStatusError)
    answer = httpx.Response(status, request=httpx.Request("POST", "https://api.example/v1"))
    return kind(text, response=answer, body=None)


LOW = "Your credit balance is too low to access the Anthropic API."


@pytest.mark.parametrize("state", [db.ARRIVED, db.MATCHED, db.JUDGED])
@pytest.mark.parametrize(
    "error, problem",
    [(api_error(401), "key"), (api_error(403), "key"), (api_error(402), "credit"),
     (api_error(400, LOW), "credit")],
)
def test_a_refused_account_costs_no_item_an_attempt_and_work_goes_on_after(
    tmp_path, state, error, problem
):
    s = Setup(tmp_path, at_once=1)
    ids = [s.add() for _ in range(3)]
    for case_id in ids:
        s.to_state(case_id, state)
    before = len(s.model.calls)

    def refuse(kind, content):
        raise error

    s.model.on_call = refuse
    for _ in range(4):  # more passes than an item has attempts
        assert s.prepare.step() == 0
        assert s.prepare.problem == problem
        assert not s.prepare.answered
    assert len(s.model.calls) == before + 4  # one try in each pass: the other items never start
    for case_id in ids:
        assert (s.item(case_id).state, s.item(case_id).attempts) == (state, 0)
    s.model.on_call = None
    assert s.prepare.step() == 3
    assert s.prepare.problem is None and s.prepare.answered


@pytest.mark.parametrize("error", [api_error(400), api_error(429), api_error(500), RuntimeError(LOW)])
def test_a_failure_of_one_call_is_no_problem_of_the_account(tmp_path, error):
    s = Setup(tmp_path)
    case_id = s.add()

    def refuse(kind, content):
        raise error

    s.model.on_call = refuse
    s.prepare.step()
    assert s.prepare.problem is None
    assert s.item(case_id).attempts == 1


def test_two_hundred_items_run_at_most_at_once_and_one_failure_stops_no_other(tmp_path):
    s = Setup(tmp_path, at_once=8)
    s.model.pause = 0.004
    bad = {7, 99, 150}
    ids = [s.add(LETTER + f"Ref: {n}\n") for n in range(200)]

    def hook(kind, content):
        if kind == "fields" and any(f"Ref: {n}\n" in content for n in bad):
            raise RuntimeError("one letter failed")

    s.model.on_call = hook
    moved = s.prepare.step()
    assert moved == 197
    assert 1 < s.model.peak <= 8
    for number, case_id in enumerate(ids):
        item = s.item(case_id)
        if number in bad:
            assert (item.state, item.attempts) == (db.ARRIVED, 1)
        else:
            assert (item.state, item.attempts) == (db.MATCHED, 0)
    assert s.model.count("fields") == 200
    assert s.model.running == 0


# --- criterion 6 --------------------------------------------------------


def test_a_letter_that_exists_is_never_drafted_again(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, db.JUDGED)
    s.store.write_file(case_id, "letter.txt", b"The letter a person edited.\n")
    assert s.prepare.step() == 1
    assert s.item(case_id).state == db.REVIEW
    assert file_of(s, case_id, "letter.txt") == b"The letter a person edited.\n"
    assert s.model.count("draft") == 0


def test_a_letter_that_appears_while_drafting_is_kept(tmp_path):
    s = Setup(tmp_path)
    case_id = s.add()
    s.to_state(case_id, db.JUDGED)

    def appear(kind, content):
        if kind == "draft":
            s.store.write_file(case_id, "letter.txt", b"Written meanwhile.\n")

    s.model.on_call = appear
    assert s.prepare.step() == 1
    assert s.model.count("draft") == 1
    assert s.item(case_id).state == db.REVIEW
    assert file_of(s, case_id, "letter.txt") == b"Written meanwhile.\n"
    assert file_of(s, case_id, "letter.json") is None


# --- criterion 7 --------------------------------------------------------


class Crash(BaseException):
    """The process stops here."""


class Crashing(Queue):
    def __init__(self, home, at):
        super().__init__(home)
        self.at = at
        self.crashed = False

    def move(self, case_id, from_state, to_state, **changes):
        if from_state == self.at and not self.crashed:
            self.crashed = True
            raise Crash
        return super().move(case_id, from_state, to_state, **changes)


FILES = (
    "letter_facts.json",
    "recommendation.json",
    "letter.json",
    "letter.txt",
    "text/denial.txt.txt",
    f"text/{NOTE_NAME}.txt",
)


def end_of(s, case_id):
    item = s.item(case_id)
    files = {r: file_of(s, case_id, r) for r in FILES}
    case = s.store.case(case_id)
    case.pop("id")
    case.pop("created")
    return (item.state, item.probability, item.deadline, item.amount_cents), files, case


@pytest.mark.parametrize("stage", STAGES)
def test_a_restart_after_a_stage_wrote_its_files_ends_in_the_same_place(tmp_path, stage):
    clean = Setup(tmp_path / "clean")
    reference = clean.add()
    while clean.prepare.step():
        pass
    expected = end_of(clean, reference)
    assert expected[0][0] == db.REVIEW
    kinds = clean.model.kinds()

    s = Setup(tmp_path / "home")
    case_id = s.add()
    crashing = Crashing(s.home, stage)
    s.make(crashing)
    with pytest.raises(Crash):
        for _ in range(3):
            s.prepare.step()
    assert crashing.crashed
    assert s.item(case_id).state == stage
    s.make(Queue(s.home))
    while s.prepare.step():
        pass
    assert end_of(s, case_id) == expected
    again = s.model.kinds()
    for kind in set(kinds):
        assert again.count(kind) <= kinds.count(kind) * 2
    stage_kinds = {db.ARRIVED: ["fields"], db.MATCHED: ["extract"], db.JUDGED: []}
    for kind in kinds:
        allowed = 2 if kind in stage_kinds[stage] else 1
        # the letter was stored before the crash, so it is not drafted a second time
        assert again.count(kind) == allowed
    assert len(again) == len(kinds) + len(stage_kinds[stage])


# --- criterion 8 --------------------------------------------------------


WORK = Path(prepare_module.__file__).parent


def test_no_module_of_work_imports_the_approval():
    modules = sorted(WORK.glob("*.py"))
    assert WORK / "prepare.py" in modules
    for path in modules:
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                assert "approval" not in name, (path, name)
                assert "web.approve" not in name, (path, name)


def test_no_stage_moves_an_item_to_approved_or_closed(tmp_path):
    source = (WORK / "prepare.py").read_text()
    # The two states are named in exactly these places and no other: `_same_claim` skips closed
    # items, `_join` closes the 835 item it joined, `_fold` reads approved items and closes the
    # arriving letter's own item. A stage never approves; a new use anywhere fails here.
    allowed = {"_same_claim": ["CLOSED"], "_join": ["CLOSED"], "_fold": ["APPROVED", "CLOSED"]}
    found: dict[str, list[str]] = {}
    tree = ast.parse(source)
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef):
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Name | ast.Attribute):
                name = getattr(node, "id", getattr(node, "attr", ""))
                if name in ("APPROVED", "CLOSED"):
                    found.setdefault(func.name, []).append(name)
            if isinstance(node, ast.Constant):
                assert node.value not in ("approved", "closed")
    assert {k: sorted(v) for k, v in found.items()} == allowed
    s = Setup(tmp_path)
    for _ in range(3):
        s.add()
    s.add(name="scan.xyz")
    s.add(LETTER, member_name="")
    while s.prepare.step():
        pass
    counts = s.queue.counts()
    assert counts[db.APPROVED] == counts[db.CLOSED] == 0
    assert counts[db.REVIEW] >= 3
    assert counts[db.NEEDS_PERSON] == 1
    assert all(counts[state] == 0 for state in (db.ARRIVED, db.MATCHED, db.JUDGED, db.STAFF))
