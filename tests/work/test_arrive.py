import io
import os
import socket
from datetime import UTC, datetime, timedelta

import pytest
from test_prepare import LETTER, LETTER_DATE, NOTE_NAME, TODAY, Model, Setup, api_error

from denial_appeals.queue import db
from denial_appeals.queue.db import Queue
from denial_appeals.web import settings
from denial_appeals.work import __main__ as program
from denial_appeals.work import arrive
from denial_appeals.work.arrive import Arrivals

KEY = "sk-ant-" + "synthetic-" + "abcdefgh1234"
TOKEN = "tok-" + "synthetic-" + "zzzz9999"
ISA = [
    "ISA", "00", " " * 10, "00", " " * 10, "ZZ", "PAYER".ljust(15), "ZZ", "CLINIC".ljust(15),
    "261201", "1253", "^", "00501", "000000905", "0", "T", ":",
]  # fmt: skip


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("the tests of this card use no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def era(*claims, payer="ACME HEALTH"):
    """An 835 file. A claim is (clinic number, payer number, last, first, code, amount)."""
    body = ["BPR*I*0*C*CHK************20261130", f"N1*PR*{payer}"]
    for clinic, number, last, first, code, amount in claims:
        body.append(f"CLP*{clinic}*4*{amount}*0*0*12*{number}")
        body.append(f"NM1*QC*1*{last}*{first}****MI*M1")
        if code:
            body.append(f"CAS*CO*{code}*{amount}")
    segments = ["ST*835*0001", *body]
    segments.append(f"SE*{len(segments) + 1}*0001")
    lines = ["*".join(ISA), "GS*HP*PAYER*CLINIC*20261201*1253*77*X*005010X221A1", *segments]
    lines += ["GE*1*77", "IEA*1*000000905"]
    return ("~".join(lines) + "~").encode()


JANE = ("CL-7", "C-998", "ROE", "JANE", "50", "500.00")


class World:
    def __init__(self, home):
        self.s = Setup(home)
        self.home = home
        self.arrivals = Arrivals(home, self.s.queue, self.s.store)

    def put(self, folder, name, data):
        path = self.home / "inbox" / folder / name
        path.write_bytes(data)
        return path

    def pass_twice(self):
        """Two passes: the first only looks at a new file, the second takes it."""
        first = self.arrivals.run_pass()
        second = self.arrivals.run_pass()
        return first, second

    def items(self, state):
        return self.s.queue.in_state(state, 100)

    def open_items(self):
        return [i for st in db.STATES if st != db.CLOSED for i in self.items(st)]


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def names(home, folder):
    return sorted(p.name for p in (home / "inbox" / folder).iterdir())


# --- criterion 1 --------------------------------------------------------


def test_an_835_gives_one_item_for_each_denial(w):
    other = ("CL-8", "P-2", "DOE", "JOHN", "16", "50.00")
    paid = ("CL-9", "P-3", "LEE", "ANN", "", "10.00")
    w.put("835", "a.835", era(JANE, other, paid))
    first, second = w.pass_twice()
    assert (first.items, second.items) == (0, 2)
    waiting = w.items(db.WAITING_LETTER)
    staff = w.items(db.STAFF)
    assert len(waiting) == 1 and len(staff) == 1
    item = waiting[0]
    assert (item.source, item.payer, item.claim_number) == ("835", "ACME HEALTH", "C-998")
    assert (item.other_claim_number, item.member_name) == ("CL-7", "ROE, JANE")
    assert item.amount_cents == 50000
    assert "prior authorization" in item.note or "medically necessary" in item.note
    assert staff[0].claim_number == "P-2" and staff[0].amount_cents == 5000
    assert "modifier" not in staff[0].note and "claim" in staff[0].note
    assert w.s.store.case(item.case_id)["member_name"] == "ROE, JANE"
    assert sum(w.s.queue.counts().values()) == 2  # the paid claim made no item
    assert names(w.home, "done") == ["a.835"] and names(w.home, "835") == []


# --- criterion 2 --------------------------------------------------------


def arrive_pair(w, letter=LETTER):
    w.put("835", "a.835", era(JANE))
    w.pass_twice()
    waiting = w.items(db.WAITING_LETTER)
    assert len(waiting) == 1
    w.put("letters", "denial.txt", letter.encode())
    w.pass_twice()
    arrived = w.items(db.ARRIVED)
    assert len(arrived) == 1
    return waiting[0], arrived[0]


def test_a_letter_joins_the_waiting_item_of_its_claim(w):
    old, new = arrive_pair(w)
    assert w.s.store.documents(new.case_id) == ["denial.txt"]
    w.s.prepare.step()
    mine = w.s.item(new.case_id)
    assert mine.state == db.MATCHED
    assert mine.amount_cents == 50000  # the 835's amount, not the letter's 1,234.50
    assert mine.other_claim_number == "CL-7"
    assert mine.deadline == LETTER_DATE + timedelta(days=180)
    closed = w.s.item(old.case_id)
    assert closed.state == db.CLOSED
    assert closed.note == f"Joined with {new.case_id}"
    assert [i.case_id for i in w.open_items()] == [new.case_id]


def test_a_stop_between_the_two_steps_is_put_right_by_running_the_stage_again(w):
    old, new = arrive_pair(w)
    real = w.s.queue.move
    calls = []

    def stop_once(case_id, from_state, to_state, **changes):
        if case_id == old.case_id and not calls:
            calls.append(1)
            raise OSError("stopped")
        return real(case_id, from_state, to_state, **changes)

    w.s.queue.move = stop_once
    w.s.prepare.step()
    assert calls and w.s.item(old.case_id).state == db.WAITING_LETTER
    assert w.s.item(new.case_id).state == db.ARRIVED
    w.s.prepare.step()
    assert w.s.item(old.case_id).state == db.CLOSED
    assert w.s.item(new.case_id).state == db.MATCHED
    assert w.s.item(new.case_id).amount_cents == 50000
    assert len(w.open_items()) == 1


def test_with_two_waiting_items_or_none_the_letter_goes_on_alone(w):
    w.put("835", "a.835", era(JANE))
    w.put(
        "835",
        "b.835",
        era(("C-998", "P-55", "ROE", "JANE", "50", "700.00")),  # by clinic number
    )
    w.pass_twice()
    assert len(w.items(db.WAITING_LETTER)) == 2
    w.put("letters", "denial.txt", LETTER.encode())
    w.pass_twice()
    w.s.prepare.step()
    mine = w.items(db.MATCHED)[0]
    assert mine.amount_cents == 123450
    assert len(w.items(db.WAITING_LETTER)) == 2 and not w.items(db.CLOSED)


def test_a_letter_of_another_member_is_not_joined(w):
    w.put("835", "a.835", era(("CL-7", "C-998", "ROE", "RICK", "50", "500.00")))
    w.pass_twice()
    w.put("letters", "denial.txt", LETTER.encode())  # Jane Roe, the same last name and claim
    w.pass_twice()
    w.s.prepare.step()
    assert len(w.items(db.WAITING_LETTER)) == 1 and not w.items(db.CLOSED)
    assert w.items(db.MATCHED)[0].amount_cents == 123450


def test_a_letter_is_not_joined_to_another_member_or_another_payer(w):
    w.put("835", "a.835", era(("CL-7", "C-998", "ROE", "JOHN", "50", "500.00")))
    w.put("835", "b.835", era(JANE, payer="Globex Insurance"))  # Jane Roe, the other payer
    w.pass_twice()
    w.put("letters", "denial.txt", LETTER.encode())  # Jane Roe of Acme Health Plan
    w.pass_twice()
    w.s.prepare.step()
    assert len(w.items(db.WAITING_LETTER)) == 2 and not w.items(db.CLOSED)
    assert w.items(db.MATCHED)[0].amount_cents == 123450


def test_a_refused_file_never_takes_the_place_of_another_files_reason(w):
    old = w.home / "inbox" / "refused" / "x.txt.reason.txt"
    old.write_text("kept")
    w.put("letters", "x.txt", b"")
    w.pass_twice()
    assert old.read_text() == "kept"
    assert sorted(names(w.home, "refused")) == ["2-x.txt", "2-x.txt.reason.txt", "x.txt.reason.txt"]


def test_free_names_are_tried_up_to_a_limit_then_a_random_one_is_used(w, monkeypatch):
    monkeypatch.setattr(arrive, "MAX_NAME_TRIES", 3)
    for name in ("x.txt", "2-x.txt", "3-x.txt"):
        (w.home / "inbox" / "done" / name).write_text("old")
    target = w.arrivals._target("done", "x.txt")
    assert target.parent.name == "done" and target.name.endswith(".txt")
    assert target.name not in ("x.txt", "2-x.txt", "3-x.txt") and not target.exists()


def test_an_835_after_its_letter_makes_no_item_and_the_letter_keeps_its_state(w):
    w.put("letters", "denial.txt", LETTER.encode())
    w.pass_twice()
    w.s.prepare.step()
    mine = w.items(db.MATCHED)[0]
    w.put("835", "a.835", era(JANE))
    w.pass_twice()
    after = w.s.item(mine.case_id)
    assert after.state == db.MATCHED
    assert (after.amount_cents, after.other_claim_number) == (50000, "CL-7")
    assert sum(w.s.queue.counts().values()) == 1


# --- criterion 3 --------------------------------------------------------


def test_the_same_file_or_the_same_claim_again_adds_nothing(w):
    data = era(JANE)
    w.put("835", "a.835", data)
    w.pass_twice()
    item = w.items(db.WAITING_LETTER)[0]
    w.put("835", "renamed.edi", data)
    w.pass_twice()
    assert sum(w.s.queue.counts().values()) == 1
    assert w.s.item(item.case_id) == item
    w.put("835", "later.835", era(("CL-7", "C-998", "ROE", "JANE", "197", "650.00")))
    w.pass_twice()
    assert sum(w.s.queue.counts().values()) == 1
    after = w.s.item(item.case_id)
    assert after.note.startswith("The payer answered again")
    assert (after.amount_cents, after.state, after.claim_number) == (50000, item.state, "C-998")
    assert names(w.home, "done") == ["a.835", "later.835", "renamed.edi"]


def test_the_same_claim_with_no_payer_number_is_found_by_the_clinics(w):
    w.put("835", "a.835", era(("CL-7", "", "ROE", "JANE", "16", "50.00")))
    w.pass_twice()
    w.put("835", "b.835", era(("CL-7", "", "ROE", "JANE", "16", "60.00")))
    w.pass_twice()
    assert sum(w.s.queue.counts().values()) == 1


def test_the_same_claim_number_of_another_payer_is_another_claim(w):
    w.put("835", "a.835", era(JANE))
    w.put("835", "b.835", era(JANE, payer="Other Payer"))
    w.pass_twice()
    assert sum(w.s.queue.counts().values()) == 2


# --- criterion 4 --------------------------------------------------------


def test_a_second_letter_for_a_drafted_item_is_added_as_a_document(w):
    w.put("letters", "denial.txt", LETTER.encode())
    w.pass_twice()
    first = w.items(db.ARRIVED)[0]
    w.s.to_state(first.case_id, db.REVIEW)
    before = w.s.store.read_file(first.case_id, "letter.txt")
    assert before
    w.put("letters", "second.txt", (LETTER + "Second notice.\n").encode())
    w.pass_twice()
    w.s.prepare.step()
    assert w.s.store.read_file(first.case_id, "letter.txt") == before
    assert w.s.store.documents(first.case_id) == ["denial.txt", NOTE_NAME, "second.txt"]
    item = w.s.item(first.case_id)
    assert item.state == db.REVIEW
    assert "new letter arrived" in item.note
    closed = w.items(db.CLOSED)
    assert len(closed) == 1 and closed[0].note == f"Joined with {first.case_id}"


# --- criterion 5 --------------------------------------------------------


class Stop(BaseException):
    """The process stops here."""


def test_a_file_that_is_still_being_written_is_left_alone(w):
    path = w.put("835", "a.835", era(JANE))
    assert w.arrivals.run_pass().taken == 0
    path.write_bytes(path.read_bytes() + b"\n")  # it grew between two passes
    assert w.arrivals.run_pass().taken == 0
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # only its time moved
    assert w.arrivals.run_pass().taken == 0
    assert w.arrivals.run_pass().taken == 1
    assert names(w.home, "835") == []


@pytest.mark.parametrize("folder", ["835", "letters"])
def test_a_stop_before_the_file_is_moved_adds_nothing_twice(tmp_path, monkeypatch, folder):
    w = World(tmp_path)
    data = (
        era(JANE, ("CL-8", "P-2", "DOE", "JOHN", "16", "50.00"))
        if folder == "835"
        else LETTER.encode()
    )
    w.put(folder, "file.dat" if folder == "835" else "file.txt", data)
    w.arrivals.run_pass()

    def stop(self, path):
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(Arrivals, "_finish", stop)
        with pytest.raises(Stop):
            w.arrivals.run_pass()
    stored = sum(w.s.queue.counts().values())
    assert stored == (2 if folder == "835" else 1)
    assert names(tmp_path, "done") == [] and len(names(tmp_path, folder)) == 1
    before = {i.case_id: i for st in db.STATES for i in w.items(st)}
    again = Arrivals(tmp_path, Queue(tmp_path), w.s.store)  # the program starts again
    again.run_pass()
    again.run_pass()
    assert sum(w.s.queue.counts().values()) == stored
    assert {i.case_id: i for st in db.STATES for i in w.items(st)} == before
    assert len(names(tmp_path, "done")) == 1 and names(tmp_path, folder) == []
    assert len(list((tmp_path / "cases").iterdir())) == stored


# --- criterion 6 --------------------------------------------------------


def test_a_refused_file_goes_aside_with_its_reason_and_the_next_file_is_taken(w):
    w.put("835", "bad.835", b"ISA*not an 835~")
    w.put("835", "good.835", era(JANE))
    w.put("letters", "virus.exe", b"MZ")
    w.put("letters", "big.txt", b"x" * (1024 * 1024 + 1))
    w.put("letters", "fake.pdf", b"not a pdf")
    w.put("letters", "empty.txt", b"")
    w.put("letters", "ok.txt", LETTER.encode())
    outside = w.home / "outside.txt"
    outside.write_text("secret")
    (w.home / "inbox" / "letters" / "link.txt").symlink_to(outside)
    (w.home / "inbox" / "letters" / "folder.txt").mkdir()
    (w.home / "inbox" / "letters" / "folder.txt" / "inner.txt").write_text("x")
    w.put("letters", ".hidden.txt", LETTER.encode())
    w.pass_twice()
    refused = names(w.home, "refused")
    for name in ("bad.835", "virus.exe", "big.txt", "fake.pdf", "empty.txt"):
        assert name in refused
        reason = (w.home / "inbox" / "refused" / f"{name}.reason.txt").read_text()
        assert "was not taken" in reason and len(reason.splitlines()) >= 3
    assert len(refused) == 10
    assert "link.txt" in names(w.home, "letters") and "folder.txt" in names(w.home, "letters")
    assert ".hidden.txt" in names(w.home, "letters")
    assert (w.home / "inbox" / "letters" / "folder.txt" / "inner.txt").exists()
    assert (
        outside.read_text() == "secret" and (w.home / "inbox" / "letters" / "link.txt").is_symlink()
    )
    assert names(w.home, "done") == ["good.835", "ok.txt"]
    assert len(w.items(db.WAITING_LETTER)) == 1 and len(w.items(db.ARRIVED)) == 1


def test_a_file_that_fails_again_and_again_is_counted_then_refused(w, monkeypatch):
    def broken(self, path, data, counts):
        raise RuntimeError("boom")

    monkeypatch.setattr(Arrivals, "_take_letter", broken)
    w.put("letters", "a.txt", LETTER.encode())
    w.put("835", "a.835", era(JANE))
    w.arrivals.run_pass()
    counts = [w.arrivals.run_pass() for _ in range(arrive.MAX_FILE_ERRORS)]
    assert counts[0].errors == 1 and counts[0].taken == 1  # the 835 next to it was taken
    assert counts[-1].refused == 1
    assert "a.txt" in names(w.home, "refused")


# --- criterion 7 --------------------------------------------------------


def run(home, monkeypatch, *args, **kwargs):
    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(home))
    out = io.StringIO()
    code = program.main(["--once", *args], out=out, sleep=lambda s: None, **kwargs)
    return code, out.getvalue()


def test_two_programs_never_work_at_once_and_an_expired_lease_is_taken(tmp_path, monkeypatch):
    start = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    queue = Queue(tmp_path)
    assert queue.lease("another program", start, program.LEASE_SECONDS)
    code, out = run(tmp_path, monkeypatch, now=lambda: start + timedelta(seconds=30))
    assert code == 1 and out.strip() == program.BUSY
    assert queue.lease_until().startswith("2026-12-22T09:01:00")  # it was not touched
    code, out = run(tmp_path, monkeypatch, now=lambda: start + timedelta(seconds=61))
    assert code == 0 and program.BUSY not in out
    assert program.LEASE_SECONDS == 60


def test_a_program_renews_its_lease_on_each_pass_and_lets_it_go_at_its_end(tmp_path, monkeypatch):
    start = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    seen = []
    queue = Queue(tmp_path)

    class Stopper:
        def __init__(self):
            self.waits = 0

        def is_set(self):
            return False

        def wait(self, seconds):
            seen.append(queue.lease_until())
            self.waits += 1
            return self.waits >= 3

    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path))
    clock = iter(start + timedelta(seconds=10 * n) for n in range(100))
    code = program.main([], out=io.StringIO(), now=lambda: next(clock), stop=Stopper())
    assert code == 0 and len(seen) == 3
    assert len(set(seen)) == 3  # each pass pushed the end of the lease on
    assert queue.lease("someone else", start + timedelta(seconds=1000), 60)


# --- criterion 8 --------------------------------------------------------


def test_with_no_key_files_are_taken_no_model_is_called_and_it_says_so_once(tmp_path, monkeypatch):
    (tmp_path / "inbox" / "letters").mkdir(parents=True)
    (tmp_path / "inbox" / "letters" / "denial.txt").write_bytes(LETTER.encode())
    model = Model()

    class Stopper:
        def __init__(self):
            self.waits = 0

        def wait(self, seconds):
            self.waits += 1
            return self.waits >= 3

    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path))
    out = io.StringIO()
    code = program.main([], client=model, out=out, stop=Stopper())
    assert code == 0
    text = out.getvalue()
    assert text.count(program.NO_KEY) == 1
    assert model.calls == []
    queue = Queue(tmp_path)
    assert queue.counts()[db.ARRIVED] == 1
    assert "new case-" in text


def test_a_refused_key_is_said_once_tried_again_later_and_a_new_key_goes_on(tmp_path, monkeypatch):
    settings.set_api_key(tmp_path, KEY)
    (tmp_path / "inbox" / "letters").mkdir(parents=True)
    (tmp_path / "inbox" / "letters" / "denial.txt").write_bytes(LETTER.encode())
    model = Model()

    def refuse(kind, content):
        raise api_error(401)

    model.on_call = refuse
    clock = [datetime(2026, 3, 9, 12, tzinfo=UTC)]
    calls = []  # the model calls made by the end of each pass

    class Script:
        def wait(self, seconds):
            calls.append(len(model.calls))
            clock[0] += timedelta(seconds=program.PASS_SECONDS)
            done = len(calls)
            if done == 5:
                assert settings.key_problem(tmp_path) == "key"
                assert Queue(tmp_path).counts()[db.ARRIVED] == 1
                clock[0] += timedelta(seconds=program.RETRY_SECONDS)
            if done == 7:
                model.on_call = None
                settings.set_api_key(tmp_path, KEY + "2")
                assert settings.key_problem(tmp_path) is None
            return done == 8

    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path))
    out = io.StringIO()
    assert program.main([], client=model, now=lambda: clock[0], out=out, stop=Script()) == 0
    first = calls.index(1)  # the pass that took the file and tried the key
    assert first < 4
    assert calls[first:6] == [1] * (5 - first) + [2]  # not again until the wait is over
    assert calls[6] == 2
    assert calls[7] > 2  # the new key is tried at once
    assert out.getvalue().count(program.REFUSED["key"]) == 1
    assert KEY not in out.getvalue()
    assert settings.key_problem(tmp_path) is None


def test_the_output_has_counts_and_case_ids_but_no_name_number_text_key_or_token(
    tmp_path, monkeypatch
):
    settings.set_api_key(tmp_path, KEY)
    settings.set_queue_settings(tmp_path, {"ehr_token": TOKEN, "daily_limit_usd": 50})
    settings.set_sender(
        tmp_path, {"sender_name": "Dr Lee", "sender_role": "Physician", "clinic_name": "Main"}
    )
    (tmp_path / "inbox" / "letters").mkdir(parents=True)
    (tmp_path / "inbox" / "letters" / "denial.txt").write_bytes(LETTER.encode())
    (tmp_path / "inbox" / "835").mkdir(parents=True)
    (tmp_path / "inbox" / "835" / "a.835").write_bytes(era(JANE))
    model = Model()
    code, text = run(tmp_path, monkeypatch, client=model, today=lambda: TODAY)
    assert code == 0 and "prepare: moved" in text
    assert model.calls  # with a key the model is called
    for secret in ("Jane", "Roe", "ROE", "C-998", "CL-7", "Zeta", "Acme", "denial.txt", KEY, TOKEN):
        assert secret not in text
    assert "arrivals: taken 2" in text


# --- the folders ----------------------------------------------------------


def test_the_folders_are_made_when_missing(tmp_path):
    Arrivals(tmp_path / "new home")
    for name in ("835", "letters", "done", "refused"):
        assert (tmp_path / "new home" / "inbox" / name).is_dir()


def test_one_pass_of_the_program_takes_a_file_that_was_there_from_the_start(tmp_path, monkeypatch):
    (tmp_path / "inbox" / "835").mkdir(parents=True)
    (tmp_path / "inbox" / "835" / "a.835").write_bytes(era(JANE))
    code, text = run(tmp_path, monkeypatch)
    assert code == 0 and "items 1" in text
    assert Queue(tmp_path).counts()[db.WAITING_LETTER] == 1
