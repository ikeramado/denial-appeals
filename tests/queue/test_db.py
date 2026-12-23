import stat
import threading
from datetime import UTC, date, datetime, timedelta

import pytest

from denial_appeals.queue import db
from denial_appeals.queue.db import Item, Queue

TODAY = date(2026, 12, 22)


def cid(n: int) -> str:
    return f"case-20261222-100000-a{n:03d}"


def item(n: int, **fields) -> Item:
    return Item(case_id=cid(n), state=db.ARRIVED, **fields)


def test_states_have_their_values():
    assert db.STATES == (
        "waiting_letter", "arrived", "matched", "judged", "review",
        "not_advised", "needs_person", "staff", "approved", "closed",
    )  # fmt: skip


def test_add_get_and_duplicate(tmp_path):
    queue = Queue(tmp_path)
    first = item(1, payer="P", deadline=date(2027, 1, 5), amount_cents=500, probability=0.5)
    assert queue.add(first) is True
    assert queue.add(item(1, payer="other")) is False
    got = queue.get(cid(1))
    assert got is not None
    assert got.payer == "P"
    assert got.deadline == date(2027, 1, 5)
    assert got.created and got.updated
    assert queue.get(cid(2)) is None


def test_move_only_from_the_expected_state(tmp_path):
    queue = Queue(tmp_path)
    queue.add(item(1))
    assert queue.move(cid(1), db.MATCHED, db.JUDGED, note="x") is False
    after = queue.get(cid(1))
    assert after.state == db.ARRIVED and after.note == ""
    assert queue.move(cid(1), db.ARRIVED, db.MATCHED, note="x", attempts=2) is True
    after = queue.get(cid(1))
    assert (after.state, after.note, after.attempts) == (db.MATCHED, "x", 2)
    assert queue.move(cid(2), db.ARRIVED, db.MATCHED) is False


def test_two_threads_moving_the_same_item_get_one_true(tmp_path):
    queue = Queue(tmp_path)
    queue.add(item(1))
    results = []
    barrier = threading.Barrier(8)

    def run():
        barrier.wait()
        results.append(queue.move(cid(1), db.ARRIVED, db.MATCHED))

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8
    assert results.count(True) == 1
    assert results.count(False) == 7


def test_bad_state_field_or_id_raises_and_writes_nothing(tmp_path):
    queue = Queue(tmp_path)
    queue.add(item(1))
    with pytest.raises(ValueError):
        queue.move(cid(1), db.ARRIVED, "nonsense")
    with pytest.raises(ValueError):
        queue.move(cid(1), "nonsense", db.MATCHED)
    with pytest.raises(ValueError):
        queue.move(cid(1), db.ARRIVED, db.MATCHED, note="x", colour="red")
    with pytest.raises(ValueError):
        queue.move("../etc", db.ARRIVED, db.MATCHED)
    with pytest.raises(ValueError):
        queue.set(cid(1), note="x", colour="red")
    with pytest.raises(ValueError):
        queue.set(cid(1), state="nonsense")
    with pytest.raises(ValueError):
        queue.set("bad id", note="x")
    with pytest.raises(ValueError):
        queue.add(Item(case_id="bad id", state=db.ARRIVED))
    with pytest.raises(ValueError):
        queue.add(Item(case_id=cid(2), state="nonsense"))
    after = queue.get(cid(1))
    assert after.state == db.ARRIVED and after.note == ""
    assert queue.get(cid(2)) is None
    assert sum(queue.counts().values()) == 1


def test_page_order(tmp_path):
    queue = Queue(tmp_path)
    soon = TODAY + timedelta(days=14)
    later = TODAY + timedelta(days=15)
    items = [
        item(1, deadline=later, amount_cents=100, probability=0.1),  # rest, 10
        item(2),  # no deadline
        item(3, deadline=later),  # rest, unknown amount and chance
        item(4, deadline=soon),  # urgent, later
        item(5, deadline=TODAY - timedelta(days=3)),  # past, first
        item(6, deadline=later, amount_cents=1000, probability=0.5),  # rest, 500
        item(7, deadline=later, amount_cents=100, probability=0.1),  # rest, 10 tie with 1
        item(8, deadline=later, amount_cents=900),  # rest, unknown chance
    ]
    for one in reversed(items):
        assert queue.add(one)
    order = [i.case_id for i in queue.page(db.STATES, TODAY, 0, 50)]
    assert order == [cid(n) for n in (5, 4, 2, 6, 1, 7, 3, 8)]
    assert [i.case_id for i in queue.page(db.STATES, TODAY, 2, 3)] == [cid(n) for n in (2, 6, 1)]
    assert queue.page([db.REVIEW], TODAY, 0, 50) == []


def test_find_claim_matches_digits_letters_and_last_name(tmp_path):
    queue = Queue(tmp_path)
    queue.add(item(1, claim_number="ab-12 3", member_name="Pat Example"))
    queue.add(item(2, claim_number="ZZ", other_claim_number="ab/123", member_name="Example, Pat"))
    queue.add(item(3, claim_number="AB123", member_name="Pat Other"))
    found = queue.find_claim("Ab 123", "PAT EXAMPLE")
    assert sorted(i.case_id for i in found) == [cid(1), cid(2)]
    assert [i.case_id for i in queue.find_claim("AB123", "Another, Sam")] == []
    assert [i.case_id for i in queue.find_claim("AB123", "Other, Sam")] == [cid(3)]
    assert [i.case_id for i in queue.find_claim("AB123", "Sam Other")] == [cid(3)]
    assert queue.find_claim("", "Pat Example") == []
    assert queue.find_claim("AB123", "Nobody") == []


def test_second_queue_reads_spend_and_file_mode(tmp_path):
    first = Queue(tmp_path)
    first.add(item(1, amount_cents=700))
    first.spend(cid(1), TODAY, "m", 10, 5, 0.25)
    first.spend(cid(1), TODAY, "m", 10, 5, 0.5)
    first.spend(cid(1), TODAY - timedelta(days=1), "m", 1, 1, 1.0)
    first.mark_file("abc", "a.835")
    second = Queue(tmp_path)
    got = second.get(cid(1))
    assert got.cost_usd == pytest.approx(1.75)
    assert second.spent(TODAY) == pytest.approx(0.75)
    assert second.spent(TODAY + timedelta(days=1)) == 0.0
    assert second.seen_file("abc") and not second.seen_file("def")
    assert second.counts()[db.ARRIVED] == 1 and second.counts()[db.CLOSED] == 0
    assert second.at_stake_cents([db.ARRIVED]) == 700
    assert second.at_stake_cents([db.CLOSED]) == 0
    assert [i.case_id for i in second.in_state(db.ARRIVED, 10)] == [cid(1)]
    assert stat.S_IMODE((tmp_path / "queue.db").stat().st_mode) == 0o600


def test_lease(tmp_path):
    queue = Queue(tmp_path)
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    assert queue.lease_until() is None
    assert queue.lease("a", now, 60) is True
    assert queue.lease("b", now + timedelta(seconds=30), 60) is False
    assert queue.lease("a", now + timedelta(seconds=30), 60) is True
    assert datetime.fromisoformat(queue.lease_until()) == now + timedelta(seconds=90)
    assert queue.lease("b", now + timedelta(seconds=89), 60) is False
    assert queue.lease("b", now + timedelta(seconds=91), 60) is True


def test_lease_takes_text_epoch_and_naive_times(tmp_path):
    queue = Queue(tmp_path)
    start = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    assert queue.lease("a", start.isoformat(), 60) is True
    assert queue.lease("b", start.replace(tzinfo=None) + timedelta(seconds=30), 60) is False
    assert queue.lease("b", start.timestamp() + 61, 60) is True
    assert datetime.fromisoformat(queue.lease_until()) == start + timedelta(seconds=121)
    with pytest.raises(TypeError):
        queue.lease("c", object(), 60)


def test_malformed_values_raise_and_write_nothing(tmp_path):
    queue = Queue(tmp_path)
    queue.add(item(1, deadline=date(2027, 1, 5), amount_cents=500, probability=0.5))
    before = queue.get(cid(1))
    bad_changes = (
        {"deadline": "2027/01/05"},
        {"deadline": datetime(2027, 1, 5, 10, 0)},
        {"amount_cents": "12"},
        {"amount_cents": 1.5},
        {"probability": "high"},
        {"attempts": "two"},
        {"note": None},
    )
    for bad in bad_changes:
        with pytest.raises(ValueError):
            queue.set(cid(1), **bad)
        with pytest.raises(ValueError):
            queue.move(cid(1), db.ARRIVED, db.MATCHED, **bad)
    for bad in bad_changes[:5]:
        with pytest.raises(ValueError):
            queue.add(item(2, **bad))
    assert queue.get(cid(1)) == before
    assert queue.get(cid(2)) is None
    assert queue.page(db.STATES, TODAY, 0, 50) == [before]
    queue.set(cid(1), deadline=None, amount_cents=None, probability=None)
    after = queue.get(cid(1))
    assert (after.deadline, after.amount_cents, after.probability) == (None, None, None)


def test_add_many_adds_in_one_transaction_and_skips_what_cannot_be_kept(tmp_path, monkeypatch):
    queue = Queue(tmp_path)
    assert queue.add(item(1, payer="first"))
    opened = []
    real = Queue._tx

    def counting(self):
        opened.append(1)
        return real(self)

    monkeypatch.setattr(Queue, "_tx", counting)
    batch = [item(1, payer="again"), item(2), Item(case_id="not-an-id", state=db.ARRIVED), item(3)]
    assert queue.add_many(batch) == 2  # the known id and the invalid one are skipped
    assert len(opened) == 1
    assert queue.add_many([]) == 0
    assert len(opened) == 1
    assert queue.get(cid(1)).payer == "first"
    assert queue.get(cid(2)) is not None and queue.get(cid(3)) is not None
