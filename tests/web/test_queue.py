import csv
import html
import importlib.util
import io
import re
import socket
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from denial_appeals.queue import db
from denial_appeals.queue.db import Item, Queue
from denial_appeals.web import queue_view
from denial_appeals.web import settings as web_settings
from denial_appeals.web.app import create_app
from denial_appeals.web.store import Store

ORIGIN = "http://127.0.0.1:8000"
TODAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
FIELDS = {
    "member_name": "Pat Example",
    "plan_name": "Example Plan",
    "claim_number": "CLM-0001",
    "service": "Drug Zeta",
    "age_range": "41 to 50",
}
SENDER = {"sender_name": "Dr Sender", "sender_role": "Pharmacist", "clinic_name": "Example Clinic"}


def load_fake():
    path = Path(__file__).parents[1] / "fixtures" / "web" / "fake_model.py"
    spec = importlib.util.spec_from_file_location("fake_model", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fake = load_fake()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("the tests of this card use no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def cid(n: int) -> str:
    return f"case-20261222-100000-q{n:03d}"


def client(home, model=None):
    app = create_app(home, model=model, today=lambda: TODAY, now=lambda: NOW)
    return TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN})


def put(home, n, state=db.REVIEW, **fields):
    Queue(home).add(Item(case_id=cid(n), state=state, **fields))
    return cid(n)


def text_of(response):
    return html.unescape(response.text)


def rows(page_text):
    body = page_text.split("<tbody>")[1].split("</tbody>")[0]
    return re.findall(r"<tr>.*?</tr>", body, flags=re.DOTALL)


def letter_case(home, state_after=None):
    """A case made by hand with documents and a written letter (the item is in review)."""
    web_settings.set_api_key(home, "k-synthetic")
    web_settings.set_sender(home, SENDER)
    model = fake.FakeModel()
    http = client(home, model)
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    case_id = made.headers["location"].rsplit("/", 1)[1]
    for name, body in (("denial.txt", fake.DENIAL), ("note.txt", fake.NOTE)):
        http.post(f"/cases/{case_id}/documents", files={"file": (name, body.encode())})
    assert http.post(f"/cases/{case_id}/letter", follow_redirects=False).status_code == 303
    return http, case_id, model


def approve(http, case_id):
    page = http.get(f"/cases/{case_id}").text
    sha = re.search(r'name="sha256" value="([0-9a-f]{64})"', page).group(1)
    data = {"sha256": sha, "by": "Dr Sender", "confirm": "yes"}
    return http.post(f"/cases/{case_id}/letter/approve", data=data, follow_redirects=False)


def state_of(home, case_id):
    return Queue(home).get(case_id).state


# criterion 1


def test_the_queue_page_lists_items_in_page_order_with_every_column_and_tabs(tmp_path):
    soon = put(tmp_path, 1, member_name="Soon Member", payer="Plan A", service="MRI",
               deadline=date(2026, 12, 25), amount_cents=123456, probability=0.6, cost_usd=0.5)  # fmt: skip
    past = put(tmp_path, 2, member_name="Past Member", deadline=date(2026, 12, 20))
    none = put(tmp_path, 3, member_name="Open Member")
    put(tmp_path, 4, db.NEEDS_PERSON, member_name="Person Member")
    put(tmp_path, 5, db.MATCHED, member_name="Prep Member")
    put(tmp_path, 6, db.JUDGED, member_name="Judged Member")
    put(tmp_path, 7, db.CLOSED, member_name="Closed Member")
    http = client(tmp_path)
    page = text_of(http.get("/"))
    queue = Queue(tmp_path)
    expected = queue.page([db.REVIEW], TODAY, 0, 50)
    assert [i.case_id for i in expected] == [past, soon, none]
    found = rows(page)
    assert len(found) == 3
    assert [cid_ in row for cid_, row in zip([past, soon, none], found, strict=True)] == [True] * 3
    assert "2 days past" in found[0] and "not found" not in found[0]
    assert "not found" in found[2]
    assert "$1,234.56" in found[1] and "3 days left" in found[1] and "60%" in found[1]
    assert "Soon Member" in found[1] and "Plan A" in found[1] and "MRI" in found[1]
    assert "$0.5000" in found[1] and "2026-12-25" in found[1]
    assert f'href="/cases/{soon}"' in found[1]
    assert 'class="badge badge-review"' in found[1] and "To review" in found[1]
    assert found[2].count("not known") == 2  # no amount and no chance; never 0
    assert "$0.00" not in found[2].split("not known")[0]
    for label, count in (
        ("To review", 3), ("Needs a person", 1), ("In preparation", 2),
        ("Waiting for the letter", 0), ("For billing staff", 0), ("Low chance", 0),
        ("Approved", 0), ("Closed", 1),
    ):  # fmt: skip
        assert f"{label} ({count})" in page
    assert page.index("To review (3)") < page.index("Needs a person (1)")
    # Each item is under the heading of its turn, and the headings keep the order of the page.
    far = put(tmp_path, 8, member_name="Far Member", deadline=date(2027, 3, 1))
    page = text_of(http.get("/"))
    order = ["Past the deadline", past, "Due in the next 14 days", soon, "No deadline found", none,
             "Later, the most money likely to be won first", far]  # fmt: skip
    places = [page.index(x) for x in order]
    assert places == sorted(places)
    prep = text_of(http.get("/?tab=preparing"))
    assert "Prep Member" in prep and "Judged Member" in prep and "Open Member" not in prep
    assert "Closed Member" in text_of(http.get("/?tab=closed"))


def test_the_page_shows_fifty_items_and_the_next_page_the_rest(tmp_path):
    for n in range(1, 56):
        put(tmp_path, n, deadline=date(2026, 12, 23), member_name=f"M{n:03d}")
    http = client(tmp_path)
    first = text_of(http.get("/"))
    second = text_of(http.get("/?page=2"))
    assert len(rows(first)) == 50 and len(rows(second)) == 5
    ordered = [i.case_id for i in Queue(tmp_path).page([db.REVIEW], TODAY, 0, 60)]
    assert [cid(n) in row for n, row in zip(range(1, 51), rows(first), strict=True)] == [True] * 50
    assert ordered[50] == cid(51) and cid(51) in rows(second)[0]
    assert "page=2" in first and "page=2" not in second


# criterion 2


def test_with_1000_items_the_page_reads_the_files_of_at_most_50_cases(tmp_path, monkeypatch):
    queue = Queue(tmp_path)
    for n in range(1000):
        queue.add(Item(case_id=cid(n), state=db.REVIEW))
    http = client(tmp_path)
    touched = []
    for name in ("case", "read_file", "documents", "texts", "path", "cases"):
        original = getattr(Store, name)

        def counting(self, *args, _original=original, **kwargs):
            touched.append(args[0] if args else None)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Store, name, counting)
    for path in ("/", "/?page=3", "/?tab=review&page=20"):
        touched.clear()
        assert len(rows(http.get(path).text)) == 50
        assert 0 < len(set(touched)) <= 50
    touched.clear()
    assert http.get("/?tab=closed").status_code == 200
    assert len(set(touched)) == 0
    assert None not in touched  # nothing listed every case


# criterion 3


def test_the_summary_counts_money_deadlines_spend_and_the_limit(tmp_path):
    put(tmp_path, 1, amount_cents=100000, deadline=date(2026, 12, 30))
    put(tmp_path, 2, amount_cents=250050, deadline=date(2027, 3, 1))
    put(tmp_path, 3, db.APPROVED, amount_cents=999900, deadline=date(2026, 12, 23))
    put(tmp_path, 4, db.CLOSED, amount_cents=777700, deadline=date(2026, 12, 23))
    put(tmp_path, 5, db.NEEDS_PERSON, deadline=date(2026, 12, 1))
    queue = Queue(tmp_path)
    assert queue.due([db.REVIEW, db.NEEDS_PERSON], TODAY, 14) == 2
    assert queue.due([db.REVIEW], TODAY, 6) == 0
    assert queue.due([db.REVIEW], TODAY, 8) == 1
    assert queue.due([], TODAY, 14) == 0
    queue.spend(cid(1), TODAY, "m", 1, 1, 1.25)
    queue.spend(cid(1), date(2026, 12, 21), "m", 1, 1, 9.0)  # another day
    http = client(tmp_path)
    page = text_of(http.get("/"))
    summary = page.split('id="summary"')[1].split("</section>")[0]
    assert "<strong>2</strong> items wait for review" in summary
    assert "$3,500.50</strong> in items not yet approved or closed" in summary
    assert "<strong>2</strong> due in 14 days" in summary
    assert "$1.25</strong> of a daily limit of <strong>$20.00" in summary
    assert "daily limit is reached" not in summary
    assert "No program is preparing" in summary and "No API key is set" in summary
    web_settings.set_api_key(tmp_path, "k-synthetic")
    assert queue.lease("worker", NOW, 60)
    web_settings.set_queue_settings(tmp_path, {"daily_limit_usd": 1.25})
    again = text_of(client(tmp_path).get("/")).split('id="summary"')[1].split("</section>")[0]
    assert "daily limit is reached" in again
    assert "No program is preparing" not in again and "No API key is set" not in again
    assert queue.lease("worker", datetime(2026, 12, 22, 11, 0, tzinfo=UTC), 60)  # ends before now
    stale = text_of(client(tmp_path).get("/")).split('id="summary"')[1].split("</section>")[0]
    assert "No program is preparing" in stale


# criterion 4


def test_the_case_page_orders_its_sections_and_shows_the_item(tmp_path):
    http, case_id, _ = letter_case(tmp_path)
    queue = Queue(tmp_path)
    queue.set(case_id, note="Check the dates", deadline=date(2027, 1, 5), amount_cents=5000)
    Store(tmp_path).write_file(
        case_id, "letter_facts.json", b'{"deadline_quote": "within 60 days of this notice"}'
    )
    other = Store(tmp_path).new_case(FIELDS)
    queue.add(Item(case_id=other, state=db.REVIEW, deadline=date(2026, 12, 23)))
    page = text_of(http.get(f"/cases/{case_id}"))
    ids = [page.index(f'<section id="{s}"') for s in ("letter", "recommendation", "documents")]
    assert ids == sorted(ids)
    assert "Check the dates" in page and "2027-01-05" in page and "$50.00" in page
    assert "within 60 days of this notice" in page and "To review" in page
    assert re.search(r'<a href="/cases/' + other + r'">Next to review</a>', page)
    assert "Cost so far" in page
    alone = text_of(http.get(f"/cases/{other}"))
    assert f'href="/cases/{case_id}">Next to review' in alone
    assert f'href="/cases/{other}">Next to review' not in alone


# criterion 5


def test_approval_moves_the_item_and_an_edit_or_a_draft_moves_it_back(tmp_path):
    http, case_id, _ = letter_case(tmp_path)
    assert state_of(tmp_path, case_id) == db.REVIEW
    assert approve(http, case_id).status_code == 303
    assert state_of(tmp_path, case_id) == db.APPROVED
    edit = http.post(f"/cases/{case_id}/letter/edit", data={"text": "A changed letter."})
    assert edit.status_code == 200
    assert state_of(tmp_path, case_id) == db.REVIEW
    approve(http, case_id)
    assert state_of(tmp_path, case_id) == db.APPROVED
    # The letter changes behind the app's back: the log calls it a draft.
    (tmp_path / "cases" / case_id / "letter.txt").write_text("Changed by hand.")
    listing = text_of(http.get("/?tab=approved"))
    assert case_id not in listing and "Approved (0)" in listing
    assert state_of(tmp_path, case_id) == db.REVIEW
    assert "To review (1)" in listing


def test_a_ready_letter_on_an_item_that_did_not_move_is_put_right_on_the_case_page(tmp_path):
    http, case_id, _ = letter_case(tmp_path)
    approve(http, case_id)
    assert Queue(tmp_path).move(case_id, db.APPROVED, db.REVIEW)  # the move after the log failed
    page = text_of(http.get(f"/cases/{case_id}"))
    assert state_of(tmp_path, case_id) == db.APPROVED and "Approved and ready" in page
    # An approved item whose letter is a draft is put back before the case page shows it.
    (tmp_path / "cases" / case_id / "letter.txt").write_text("Changed by hand.")
    page = text_of(http.get(f"/cases/{case_id}"))
    assert state_of(tmp_path, case_id) == db.REVIEW
    assert "Approved and ready" not in page and "Draft" in page


# criterion 6


def hand_case(tmp_path, model=None):
    http = client(tmp_path, model)
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    return http, made.headers["location"].rsplit("/", 1)[1]


def test_prepare_moves_needs_person_to_arrived_and_keeps_what_was_typed(tmp_path):
    http, case_id = hand_case(tmp_path)
    assert state_of(tmp_path, case_id) == db.NEEDS_PERSON
    stale = http.post(f"/cases/{case_id}/prepare", data={"state": db.REVIEW})
    assert stale.status_code == 409 and state_of(tmp_path, case_id) == db.NEEDS_PERSON
    bad = http.post(
        f"/cases/{case_id}/prepare",
        data={"state": db.NEEDS_PERSON, "member_name": "Typed Name", "age_range": "99"},
    )
    assert bad.status_code == 400 and "Typed Name" in bad.text
    assert state_of(tmp_path, case_id) == db.NEEDS_PERSON
    done = http.post(
        f"/cases/{case_id}/prepare",
        data={"state": db.NEEDS_PERSON, "member_name": "Typed Name", "service": "New service"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    item = Queue(tmp_path).get(case_id)
    assert item.state == db.ARRIVED and item.member_name == "Typed Name"
    assert Store(tmp_path).case(case_id)["member_name"] == "Typed Name"
    assert Store(tmp_path).case(case_id)["service"] == "New service"
    again = http.post(f"/cases/{case_id}/prepare", data={"state": db.NEEDS_PERSON})
    assert again.status_code == 409 and state_of(tmp_path, case_id) == db.ARRIVED


def test_close_asks_for_a_reason_and_reopen_returns_to_needs_person(tmp_path):
    http, case_id = hand_case(tmp_path)
    nothing = http.post(f"/cases/{case_id}/close", data={"state": db.NEEDS_PERSON, "reason": " "})
    assert nothing.status_code == 400 and state_of(tmp_path, case_id) == db.NEEDS_PERSON
    stale = http.post(f"/cases/{case_id}/close", data={"state": db.REVIEW, "reason": "x"})
    assert stale.status_code == 409 and state_of(tmp_path, case_id) == db.NEEDS_PERSON
    closed = http.post(
        f"/cases/{case_id}/close",
        data={"state": db.NEEDS_PERSON, "reason": "Patient left the plan"},
        follow_redirects=False,
    )
    assert closed.status_code == 303
    item = Queue(tmp_path).get(case_id)
    assert item.state == db.CLOSED and item.note == "Patient left the plan"
    assert "Patient left the plan" in text_of(http.get(f"/cases/{case_id}"))
    wrong = http.post(f"/cases/{case_id}/reopen", data={"state": db.REVIEW})
    assert wrong.status_code == 409 and state_of(tmp_path, case_id) == db.CLOSED
    reopened = http.post(
        f"/cases/{case_id}/reopen", data={"state": db.CLOSED}, follow_redirects=False
    )
    assert reopened.status_code == 303 and state_of(tmp_path, case_id) == db.NEEDS_PERSON


@pytest.mark.parametrize("state", [s for s in db.STATES if s not in (db.APPROVED, db.CLOSED)])
def test_close_works_from_every_state_but_approved(tmp_path, state):
    case_id = put(tmp_path, 1, state)
    (tmp_path / "cases" / case_id).mkdir(parents=True)
    (tmp_path / "cases" / case_id / "case.json").write_text("{}")
    http = client(tmp_path)
    reply = http.post(f"/cases/{case_id}/close", data={"state": state, "reason": "Done"})
    assert reply.status_code == 200 and state_of(tmp_path, case_id) == db.CLOSED


def test_an_approved_item_cannot_be_closed(tmp_path):
    http, case_id, _ = letter_case(tmp_path)
    approve(http, case_id)
    reply = http.post(f"/cases/{case_id}/close", data={"state": db.APPROVED, "reason": "No"})
    assert reply.status_code == 400 and state_of(tmp_path, case_id) == db.APPROVED
    assert 'action="/cases/' + case_id + '/close"' not in http.get(f"/cases/{case_id}").text


def test_write_the_letter_anyway_uses_the_letter_route_and_moves_to_review(tmp_path):
    web_settings.set_api_key(tmp_path, "k-synthetic")
    web_settings.set_sender(tmp_path, SENDER)
    model = fake.FakeModel()
    http, case_id = hand_case(tmp_path, model)
    for name, body in (("denial.txt", fake.DENIAL), ("note.txt", fake.NOTE)):
        http.post(f"/cases/{case_id}/documents", files={"file": (name, body.encode())})
    assert Queue(tmp_path).move(case_id, db.NEEDS_PERSON, db.NOT_ADVISED)
    assert ">Write the letter</button>" in http.get(f"/cases/{case_id}").text
    calls = len(model.calls)
    stale = http.post(f"/cases/{case_id}/letter", data={"state": db.REVIEW})
    assert stale.status_code == 409 and len(model.calls) == calls
    assert state_of(tmp_path, case_id) == db.NOT_ADVISED
    done = http.post(
        f"/cases/{case_id}/letter", data={"state": db.NOT_ADVISED}, follow_redirects=False
    )
    assert done.status_code == 303 and len(model.calls) > calls
    assert state_of(tmp_path, case_id) == db.REVIEW
    assert (tmp_path / "cases" / case_id / "letter.txt").is_file()


# criterion 7


def test_details_can_be_corrected_and_a_letter_that_exists_is_not_changed(tmp_path):
    http, case_id = hand_case(tmp_path)
    fixed = {**FIELDS, "member_name": "Pat Corrected", "age_range": "51 to 64", "service": "MRI"}
    reply = http.post(f"/cases/{case_id}/fields", data=fixed)
    assert reply.status_code == 200 and "The details were saved." in reply.text
    assert "The letter is not changed" not in reply.text
    case = Store(tmp_path).case(case_id)
    assert case["member_name"] == "Pat Corrected" and case["age_range"] == "51 to 64"
    assert case["claim_number"] == "CLM-0001" and case["plan_name"] == "Example Plan"
    item = Queue(tmp_path).get(case_id)
    assert (item.member_name, item.service, item.payer) == ("Pat Corrected", "MRI", "Example Plan")
    Store(tmp_path).write_file(case_id, "letter.txt", b"A letter.")
    after = http.post(f"/cases/{case_id}/fields", data={"claim_number": "CLM-0002"})
    assert "The letter is not changed" in after.text
    assert (tmp_path / "cases" / case_id / "letter.txt").read_text() == "A letter."
    assert Queue(tmp_path).get(case_id).claim_number == "CLM-0002"
    refused = http.post(f"/cases/{case_id}/fields", data={"age_range": "99"})
    assert refused.status_code == 400
    assert Store(tmp_path).case(case_id)["age_range"] == "51 to 64"


# criterion 8


def test_a_hand_case_joins_the_queue_and_several_documents_come_in_one_form(tmp_path):
    web_settings.set_api_key(tmp_path, "k-synthetic")
    model = fake.FakeModel()
    http, case_id = hand_case(tmp_path, model)
    item = Queue(tmp_path).get(case_id)
    assert (item.state, item.source) == (db.NEEDS_PERSON, "hand")
    assert (item.member_name, item.payer, item.claim_number, item.service) == (
        "Pat Example", "Example Plan", "CLM-0001", "Drug Zeta",
    )  # fmt: skip
    assert 'name="file" multiple' in http.get(f"/cases/{case_id}").text
    files = [("file", (n, b"synthetic " + n.encode())) for n in ("a.txt", "b.txt", "c.txt")]
    reply = http.post(f"/cases/{case_id}/documents", files=files, follow_redirects=False)
    assert reply.status_code == 303
    assert Store(tmp_path).documents(case_id) == ["a.txt", "b.txt", "c.txt"]
    assert sorted(Store(tmp_path).texts(case_id)) == ["a.txt", "b.txt", "c.txt"]


def test_at_start_each_case_folder_with_no_item_gets_one(tmp_path):
    web_settings.set_api_key(tmp_path, "k-synthetic")
    web_settings.set_sender(tmp_path, SENDER)
    http, ready_id, _ = letter_case(tmp_path)
    approve(http, ready_id)
    store = Store(tmp_path)
    drafted = store.new_case(FIELDS)
    store.write_file(drafted, "letter.txt", b"A draft.")
    store.write_file(drafted, "recommendation.json", b'{"answer": "appeal", "probability": 0.7}')
    plain = store.new_case(FIELDS)
    known = put(tmp_path, 1, db.STAFF, member_name="Kept")
    (tmp_path / "cases" / known).mkdir(parents=True)
    (tmp_path / "cases" / known / "case.json").write_text("{}")
    queue = Queue(tmp_path)
    for case_id in (ready_id, drafted, plain):
        queue._read("SELECT 1")  # the queue file exists
    with queue._tx() as con:
        con.execute("DELETE FROM items WHERE case_id IN (?, ?, ?)", (ready_id, drafted, plain))
    assert queue.get(ready_id) is None
    client(tmp_path)  # the app starts
    states = {i: queue.get(i) for i in (ready_id, drafted, plain)}
    assert states[ready_id].state == db.APPROVED
    assert states[drafted].state == db.REVIEW and states[drafted].probability == 0.7
    assert states[plain].state == db.NEEDS_PERSON and states[plain].probability is None
    for item in states.values():
        assert item.source == "hand" and item.amount_cents is None and item.deadline is None
    assert queue.get(known).state == db.STAFF and queue.get(known).member_name == "Kept"
    before = queue.counts()
    queue.move(plain, db.NEEDS_PERSON, db.CLOSED, note="kept")
    client(tmp_path)  # a second start adds nothing and changes nothing
    assert queue.counts()[db.CLOSED] == before[db.CLOSED] + 1
    assert sum(queue.counts().values()) == sum(before.values())
    assert queue.get(plain).note == "kept"


def test_a_start_with_many_case_folders_writes_the_queue_in_one_transaction(tmp_path, monkeypatch):
    store = Store(tmp_path)
    made = [store.open_case({"member_name": f"M{n}"}) for n in range(30)]
    opened = []
    real = Queue._tx

    def counting(self):
        opened.append(1)
        return real(self)

    monkeypatch.setattr(Queue, "_tx", counting)
    client(tmp_path)  # the app starts
    assert len(opened) <= 2  # not one write for each of the 30 folders
    assert all(Queue(tmp_path).get(case_id) is not None for case_id in made)


# criterion 9


def test_the_csv_gives_every_item_of_the_tab_and_no_cell_runs_in_a_spreadsheet(tmp_path):
    for n in range(1, 61):
        put(
            tmp_path,
            n,
            deadline=date(2026, 12, 23),
            member_name=f"M{n:03d}",
            amount_cents=1050,
            probability=0.8 if n == 1 else None,
        )
    put(tmp_path, 100, member_name="=HYPERLINK(1)", payer="+1", service="-2", note="@x",
        claim_number="\tt", other_claim_number="\rr")  # fmt: skip
    put(tmp_path, 101, db.CLOSED, member_name="Closed")
    http = client(tmp_path)
    reply = http.get("/queue.csv?tab=review")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/csv")
    parsed = list(csv.reader(io.StringIO(reply.text)))
    assert parsed[0] == [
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
    body = parsed[1:]
    assert len(body) == 61  # more than the 50 of one page
    expected = Queue(tmp_path).page([db.REVIEW], TODAY, 0, 100)
    assert [r[0] for r in body] == [i.case_id for i in expected]
    first = body[0]
    assert first[1:] == ["review", "M001", "", "", "", "", "10.50", "2026-12-23", "0.8", "0.0", ""]
    assert reply.text.split("\n")[0] == ",".join(parsed[0])  # rows end with a plain newline
    last = body[-1]
    assert last[2:7] == ["'=HYPERLINK(1)", "'+1", "'\tt", "'\rr", "'-2"]
    assert last[7] == "" and last[8] == "" and last[11] == "'@x"
    assert "Closed" not in reply.text
    closed = list(csv.reader(io.StringIO(http.get("/queue.csv?tab=closed").text)))
    assert [r[2] for r in closed[1:]] == ["Closed"]
    assert http.get("/queue.csv?tab=nonsense").status_code == 400
    page = http.get("/").text
    assert "/queue.csv?tab=review" in page


# criterion 10


def test_settings_keep_the_record_system_its_token_and_the_daily_limit(tmp_path):
    http = client(tmp_path)
    token = "tok-" + "synthetic-" + "zzzz9999"
    page = text_of(http.get("/settings"))
    assert "Record system token: not set" in page
    saved = http.post(
        "/settings/queue",
        data={
            "ehr_url": "https://ehr.example.org/fhir",
            "ehr_token": token,
            "daily_limit_usd": "12.5",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert web_settings.queue_settings(tmp_path) == {
        "ehr_url": "https://ehr.example.org/fhir",
        "ehr_token": token,
        "daily_limit_usd": 12.5,
    }
    page = http.get("/settings").text
    assert "https://ehr.example.org/fhir" in page and "12.5" in page
    assert "Record system token: set" in page and token not in page
    kept = http.post(
        "/settings/queue",
        data={"ehr_url": "https://ehr.example.org/fhir", "ehr_token": "", "daily_limit_usd": "3"},
    )
    assert kept.status_code == 200
    assert web_settings.queue_settings(tmp_path)["ehr_token"] == token
    bad = http.post("/settings/queue", data={"ehr_url": "http://x", "daily_limit_usd": "3"})
    assert bad.status_code == 400
    assert http.post("/settings/queue", data={"daily_limit_usd": "abc"}).status_code == 400
    assert web_settings.queue_settings(tmp_path)["daily_limit_usd"] == 3


# the queue cannot be read or written


def test_a_queue_that_fails_shows_the_reason_and_keeps_the_state(tmp_path, monkeypatch):
    import sqlite3

    case_id = put(tmp_path, 1, db.APPROVED)  # no letter: reconcile wants to move it to review
    http = client(tmp_path)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Queue, "move", locked)
    listing = http.get("/?tab=approved")
    assert listing.status_code == 200 and case_id in listing.text
    monkeypatch.undo()
    assert state_of(tmp_path, case_id) == db.APPROVED
    monkeypatch.setattr(Queue, "counts", locked)
    page = http.get("/")
    assert page.status_code == 503 and "database is locked" in page.text
    monkeypatch.setattr(Queue, "page", locked)
    sheet = http.get("/queue.csv?tab=review")
    assert sheet.status_code == 503 and "database is locked" in sheet.text


# what a person or a script finds when it reads the pages as they are


def test_every_tab_is_a_link_on_every_page_and_each_link_opens_a_csv(tmp_path):
    put(tmp_path, 1, db.REVIEW, member_name="Reviewing")
    put(tmp_path, 2, db.CLOSED, member_name="Done")
    http = client(tmp_path)
    keys = [key for key, _, _ in queue_view.TABS]
    assert len(keys) == 8
    for opened in (None, "review", "closed"):
        page = text_of(http.get("/" if opened is None else f"/?tab={opened}"))
        links = re.findall(r'<a href="/\?tab=([a-z_]+)"', page)
        assert links == keys  # the open tab is a link too
        assert page.count('aria-current="page"') == 1
        for key in links:
            assert http.get(f"/queue.csv?tab={key}").status_code == 200
    assert "Reviewing" in http.get("/queue.csv?tab=review").text
    assert "Done" in http.get("/queue.csv?tab=closed").text


def test_an_approved_item_with_no_case_folder_stays_approved_and_is_exported(tmp_path):
    put(tmp_path, 1, db.APPROVED, member_name="No Folder")
    http = client(tmp_path)
    assert "No Folder" in http.get("/queue.csv?tab=approved").text
    assert "No Folder" not in http.get("/queue.csv?tab=review").text
    assert state_of(tmp_path, cid(1)) == db.APPROVED


def test_a_case_file_the_queue_cannot_keep_does_not_stop_the_others_from_joining(tmp_path):
    store = Store(tmp_path)
    odd = store.new_case(FIELDS)
    store.write_file(odd, "recommendation.json", b'{"answer": "appeal", "probability": NaN}')
    fine = store.new_case(FIELDS)
    client(tmp_path)  # the app starts
    assert Queue(tmp_path).get(odd).probability is None
    assert Queue(tmp_path).get(fine).state == db.NEEDS_PERSON


def test_a_case_folder_written_after_the_app_was_built_joins_at_the_start_and_on_the_page(
    tmp_path,
):
    store = Store(tmp_path)
    app = create_app(tmp_path, today=lambda: TODAY, now=lambda: NOW)
    early = store.new_case(FIELDS)  # written after the app was built, before the server starts
    assert Queue(tmp_path).get(early) is None
    with TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}) as http:
        item = Queue(tmp_path).get(early)  # the server's start gave it an item
        assert item is not None and item.state == db.NEEDS_PERSON and item.source == "hand"
        late = store.new_case({**FIELDS, "member_name": "Late Member"})
        assert Queue(tmp_path).get(late) is None
        page = text_of(http.get("/?tab=needs_person"))
        assert "Late Member" in page and f'href="/cases/{late}"' in page
        assert Queue(tmp_path).get(late).amount_cents is None
        later = store.new_case({**FIELDS, "member_name": "Sheet Member"})
        sheet = http.get("/queue.csv?tab=needs_person").text
        assert "Sheet Member" in sheet and later in sheet
    assert sum(Queue(tmp_path).counts().values()) == 3  # each folder got one item, no more


def test_a_tab_answers_to_its_label_and_the_names_of_its_states(tmp_path):
    put(tmp_path, 1, db.REVIEW, member_name="Reviewing")
    put(tmp_path, 2, db.MATCHED, member_name="Preparing")
    put(tmp_path, 3, db.NEEDS_PERSON, member_name="Person")
    http = client(tmp_path)
    for name, member in (
        ("To review", "Reviewing"), ("to_review", "Reviewing"), ("In preparation", "Preparing"),
        ("matched", "Preparing"), ("Needs a person", "Person"), ("needs-person", "Person"),
    ):  # fmt: skip
        sheet = http.get("/queue.csv", params={"tab": name})
        assert sheet.status_code == 200, name
        members = [r[2] for r in list(csv.reader(io.StringIO(sheet.text)))[1:]]
        assert members == [member], name
        page = text_of(http.get("/", params={"tab": name}))
        assert member in page and len(rows(page)) == 1, name
    assert http.get("/queue.csv", params={"tab": "nonsense"}).status_code == 400


def test_a_tab_with_more_items_than_one_file_may_hold_is_refused_not_cut_short(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(queue_view, "CSV_MAX_ITEMS", 3)
    monkeypatch.setattr(queue_view, "CSV_CHUNK", 2)
    for n in range(1, 4):
        put(tmp_path, n, member_name=f"M{n}")
    http = client(tmp_path)
    exact = http.get("/queue.csv?tab=review")  # as many as the limit: all of them
    assert exact.status_code == 200
    assert [r[2] for r in list(csv.reader(io.StringIO(exact.text)))[1:]] == ["M1", "M2", "M3"]
    put(tmp_path, 4, member_name="M4")
    over = http.get("/queue.csv?tab=review")
    assert over.status_code == 413
    assert "more than 3 items" in over.text and "M1" not in over.text


def test_a_damaged_queue_file_does_not_stop_the_app_and_the_page_says_why(tmp_path):
    (tmp_path / db.DB_NAME).write_bytes(b"this is not a database" * 100)
    http = client(tmp_path)  # the app starts
    shown = http.get("/")
    assert shown.status_code == 503
    assert "The queue could not be read" in text_of(shown)
