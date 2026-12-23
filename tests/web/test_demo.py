import asyncio
import hashlib
import html
import json
import re
import shutil
import socket
import sqlite3
import threading
from dataclasses import fields
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from denial_appeals.draft import citations, write
from denial_appeals.llm import client as llm_client
from denial_appeals.queue import db as queue_db
from denial_appeals.web import __main__ as web_main
from denial_appeals.web import demo, queue_view, settings
from denial_appeals.web.app import create_app

ORIGIN = "http://127.0.0.1:8000"
DEMO_DIR = Path(__file__).parents[2] / "examples" / "demo"
APPEAL, NOT_WORTH, MISSING = (
    "case-20261201-090000-apl1",
    "case-20261201-090100-dna1",
    "case-20261201-090200-mis1",
)
BANNER = (
    "Demo: invented cases and recorded answers. No real patient data. Nothing is sent to a model."
)


@pytest.fixture(autouse=True)
def no_network_no_key(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the demo uses no network, no key and no model client")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(llm_client, "make", refuse)
    monkeypatch.setattr(settings, "api_key", refuse)
    monkeypatch.setattr(settings, "set_api_key", refuse)


def visitor(app):
    return TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN})


def started():
    return create_app(demo=True, allowed_hosts=["127.0.0.1"])


def page(http, path):
    return html.unescape(http.get(path).text)


def post(http, path, **data):
    return http.post(path, data=data, follow_redirects=False)


def sha_on(text):
    return re.search(r'name="sha256" value="([0-9a-f]{64})"', text).group(1)


def documents_of(case_id):
    folder = DEMO_DIR / case_id / "documents"
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.txt"))}


def test_the_flag_or_the_variable_starts_the_demo_with_a_recorded_client(monkeypatch, tmp_path):
    built = []
    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path / "app"))
    web_main.main(["--demo"], serve=lambda app, host, port: built.append(app))
    monkeypatch.setenv(demo.DEMO_ENV, "1")
    web_main.main([], serve=lambda app, host, port: built.append(app))
    monkeypatch.delenv(demo.DEMO_ENV)
    web_main.main([], serve=lambda app, host, port: built.append(app))
    assert len(built) == 3
    for app in built[:2]:
        text = page(visitor(app), "/?tab=needs_person")  # demo cases have no letter yet
        assert BANNER in text
        assert APPEAL in text
    # The queue page of a real app says when no key is set, so it reads the key (none here).
    monkeypatch.setattr(settings, "api_key", lambda home: None)
    assert BANNER not in page(TestClient(built[2], base_url=ORIGIN), "/")


def test_the_recorded_client_answers_by_the_sha256_of_the_sorted_json():
    request = {"b": [1, 2], "a": {"y": "é", "x": None}}
    key = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    # `request` is not in sorted order (b before a, y before x): only sorting the keys finds its answer.
    assert list(request) == ["b", "a"] and list(request["a"]) == ["y", "x"]
    shuffled = request
    client = demo.RecordedClient({key: {"answer": 1}})
    reply = client.messages.create(**shuffled)
    assert reply.stop_reason == "end_turn"
    assert json.loads(reply.content[0].text) == {"answer": 1}
    with pytest.raises(demo.NoRecordedAnswer, match="no recorded answer in the demo"):
        client.messages.create(**{**shuffled, "extra": 1})


def test_the_three_invented_cases_hold_marked_documents_and_sourced_recorded_claims():
    recorded = json.loads((DEMO_DIR / demo.RECORDED).read_text(encoding="utf-8"))
    # The three cases are folders of examples/demo itself, beside recorded.json.
    folders = sorted(p.name for p in DEMO_DIR.iterdir() if p.is_dir())
    assert [f for f in folders if f in (APPEAL, NOT_WORTH, MISSING)] == [APPEAL, NOT_WORTH, MISSING]
    three = [p for c in (APPEAL, NOT_WORTH, MISSING) for p in (DEMO_DIR / c).rglob("*.txt")]
    assert len(three) == 5
    for path in three:
        assert "INVENTED EXAMPLE" in path.read_text(encoding="utf-8"), path
    names = []
    for case_id in (APPEAL, NOT_WORTH, MISSING):
        texts = documents_of(case_id)
        assert texts, case_id
        names += list(texts)
        marked = json.loads((DEMO_DIR / case_id / "case.json").read_text())
        assert "INVENTED EXAMPLE" in marked["note"], case_id
        for name, text in texts.items():
            assert "INVENTED EXAMPLE" in text, (case_id, name)
        drafted = recorded[demo.request_key(write.build_request(texts))]
        assert drafted["claims"], case_id
        citations.check(drafted["claims"], texts)
    assert len(names) == 5 and len(set(names)) == 5
    # Every recorded answer that holds claims is sourced in exactly one case's documents.
    with_claims = [a for a in recorded.values() if a.get("claims")]
    assert len(with_claims) == 3
    for answer in with_claims:
        sourced = []
        for case_id in (APPEAL, NOT_WORTH, MISSING):
            try:
                citations.check(answer["claims"], documents_of(case_id))
            except citations.UnsourcedClaim:
                continue
            sourced.append(case_id)
        assert len(sourced) == 1, answer
    wrong = {"text": "x", "document_id": "apl1_denial_letter.txt", "quote": "not in the document"}
    with pytest.raises(citations.UnsourcedClaim):
        citations.check([wrong], documents_of(APPEAL))
    http = visitor(started())
    answers = {}
    for case_id in (APPEAL, NOT_WORTH, MISSING):
        assert post(http, f"/cases/{case_id}/recommendation").status_code == 303
        answers[case_id] = page(http, f"/cases/{case_id}")
    assert "<strong>Appeal</strong>" in answers[APPEAL]
    assert "<strong>Not enough information</strong>" in answers[NOT_WORTH]
    sent = post(http, f"/cases/{MISSING}/letter")
    assert sent.status_code == 200
    text = html.unescape(sent.text)
    assert "Lab result (needed for:" in text
    assert "No letter was written" in text
    assert not (DEMO_DIR / MISSING / "letter.txt").exists()


def test_each_visitor_has_an_own_copy_that_ends_after_an_hour_and_at_two_hundred(
    monkeypatch, tmp_path
):
    now = [1000.0]
    monkeypatch.setattr(demo, "clock", lambda: now[0])
    app = started()
    copies = app.state.demo_copies
    one, two = visitor(app), visitor(app)
    assert post(one, f"/cases/{APPEAL}/recommendation").status_code == 303
    assert "How the probability is worked out" in page(one, f"/cases/{APPEAL}")
    assert "No recommendation yet" in page(two, f"/cases/{APPEAL}")
    cookies = {c.name: c.value for c in list(one.cookies.jar) + list(two.cookies.jar)}
    assert list(cookies) == [demo.COOKIE]
    assert len(copies.items) == 2
    first, second = list(copies.items)
    assert first != second and len(first) >= 32
    first_path = copies.items[first].path
    assert (first_path / "cases" / APPEAL / "recommendation.json").exists()
    assert copies.root in first_path.parents
    # The copy is in a temporary folder; the committed cases are never written.
    assert not (DEMO_DIR / APPEAL / "recommendation.json").exists()
    # After an hour the copy is removed and its visitor starts again from the examples.
    now[0] += 60 * 60 - 1
    assert "How the probability is worked out" in page(one, f"/cases/{APPEAL}")
    now[0] += 2
    assert "No recommendation yet" in page(one, f"/cases/{APPEAL}")
    assert not first_path.exists()
    # A cookie nobody issued gets a new copy and is not trusted.
    stranger = visitor(app)
    stranger.cookies.set(demo.COOKIE, "x" * 40)
    before = len(copies.items)
    reply = stranger.get("/")
    assert reply.status_code == 200
    assert len(copies.items) == before + 1
    assert "x" * 40 not in copies.items
    assert reply.headers["set-cookie"].startswith(f"{demo.COOKIE}=")
    assert "HttpOnly" in reply.headers["set-cookie"]
    # At most 200 copies at once: the oldest goes first. These 200 copies are made from the
    # three first cases only, so the test is quick; the full copy is tested elsewhere.
    small = tmp_path / "small"
    for case_id in (APPEAL, NOT_WORTH, MISSING):
        shutil.copytree(DEMO_DIR / case_id, small / case_id)
    kept = [e for e in queue_entries() if e["case_id"] in (APPEAL, NOT_WORTH, MISSING)]
    assert len(kept) == 3
    (small / demo.QUEUE).write_text(json.dumps(kept), encoding="utf-8")
    full_copy = demo.copy_cases
    monkeypatch.setattr(demo, "copy_cases", lambda target, source=None: full_copy(target, small))
    app = started()
    copies = app.state.demo_copies
    marked = visitor(app)
    marked.get("/")
    assert post(marked, f"/cases/{APPEAL}/recommendation").status_code == 303
    oldest = next(iter(copies.items))
    for _ in range(demo.MAX_COPIES - 1):
        now[0] += 1
        visitor(app).get("/")
    assert len(copies.items) == demo.MAX_COPIES and oldest in copies.items
    now[0] += 1
    visitor(app).get("/")
    assert len(copies.items) == demo.MAX_COPIES and oldest not in copies.items
    assert len(list(copies.root.iterdir())) == demo.MAX_COPIES
    assert "No recommendation yet" in page(marked, f"/cases/{APPEAL}")


def async_visitor(app):
    """A visitor whose requests run on one event loop with the others', as on a server."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"origin": ORIGIN}
    )


# How long a held request waits for the test: it outlasts the copies (each one 24 commits of
# `Queue.add`) that other visitors make meanwhile, on a loaded machine.
HELD_SECONDS = 60


def held_model_call(monkeypatch):
    """Make the recorded client wait inside a request until the test lets it go on."""
    entered, go_on = threading.Event(), threading.Event()
    original = demo.RecordedClient.create

    def held(self, **request):
        entered.set()
        assert go_on.wait(HELD_SECONDS)
        return original(self, **request)

    monkeypatch.setattr(demo.RecordedClient, "create", held)
    return entered, go_on


def test_a_copy_in_use_is_never_removed_under_its_request(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(demo, "clock", lambda: now[0])
    monkeypatch.setattr(demo, "MAX_COPIES", 2)
    entered, go_on = held_model_call(monkeypatch)
    app = started()
    copies = app.state.demo_copies

    async def scenario():
        async with async_visitor(app) as marked:
            assert (await marked.get("/")).status_code == 200
            [home] = [c.path for c in copies.items.values()]
            step = asyncio.create_task(marked.post(f"/cases/{APPEAL}/recommendation"))
            assert await asyncio.to_thread(entered.wait, 10)
            # Two new visitors while the copy serves its request: only the idle one makes room.
            for _ in range(2):
                async with async_visitor(app) as other:
                    assert (await other.get("/")).status_code == 200
                assert home.exists() and copies.count() == 2
            # An hour passes during the request: no one finds the copy, but it stays on disk.
            now[0] += 60 * 60
            async with async_visitor(app) as late:
                assert (await late.get("/")).status_code == 200
            assert home.exists()
            assert home not in [c.path for c in copies.items.values()]
            assert copies.count() == 2
            go_on.set()
            assert (await step).status_code == 303
            # Its request ended: now it is removed, and nothing it wrote comes back.
            assert not home.exists()
            assert len(list(copies.root.iterdir())) == copies.count() == 1
            again = html.unescape((await marked.get(f"/cases/{APPEAL}")).text)
            assert "No recommendation yet" in again
            assert len(list(copies.root.iterdir())) == copies.count() == 2

    asyncio.run(scenario())


def test_a_new_visitor_gets_a_busy_page_when_every_copy_is_in_use(monkeypatch):
    monkeypatch.setattr(demo, "MAX_COPIES", 1)
    entered, go_on = held_model_call(monkeypatch)
    app = started()
    copies = app.state.demo_copies

    async def scenario():
        async with async_visitor(app) as marked:
            assert (await marked.get("/")).status_code == 200
            step = asyncio.create_task(marked.post(f"/cases/{APPEAL}/recommendation"))
            assert await asyncio.to_thread(entered.wait, 10)
            async with async_visitor(app) as other:
                busy = await other.get("/")
                assert busy.status_code == 503
                text = html.unescape(busy.text)
                assert demo.BUSY_TEXT in text and BANNER in text
                assert "set-cookie" not in busy.headers
                # The visitor with a copy still works while it is busy.
                assert (await marked.get(f"/cases/{APPEAL}")).status_code == 200
                assert copies.count() == 1
                go_on.set()
                assert (await step).status_code == 303
                # Once the copy is idle, the oldest makes room again.
                assert (await other.get("/")).status_code == 200
                assert copies.count() == 1

    asyncio.run(scenario())


def test_the_wait_for_a_copy_being_made_has_a_limit(monkeypatch):
    monkeypatch.setattr(demo, "MAKE_WAIT_SECONDS", 0.2)
    app = started()
    copies = app.state.demo_copies
    started_copy, go_on = threading.Event(), threading.Event()
    original = demo.copy_cases

    def slow_copy(target, source=demo.DEMO_DIR):
        started_copy.set()
        assert go_on.wait(5)
        original(target, source)

    async def scenario():
        async with async_visitor(app) as known:
            assert (await known.get("/")).status_code == 200
            monkeypatch.setattr(demo, "copy_cases", slow_copy)
            async with async_visitor(app) as first, async_visitor(app) as second:
                making = asyncio.create_task(first.get("/"))
                assert await asyncio.to_thread(started_copy.wait, 10)
                # A visitor with a copy never waits on the copy being made.
                assert (await known.get(f"/cases/{APPEAL}")).status_code == 200
                # A second new visitor waits MAKE_WAIT_SECONDS, then gets the busy page.
                waited = await second.get("/")
                assert waited.status_code == 503
                assert demo.BUSY_TEXT in html.unescape(waited.text)
                go_on.set()
                assert (await making).status_code == 200
                assert copies.count() == 2

    asyncio.run(scenario())


def test_a_restart_starts_again_from_the_examples():
    first = started()
    http = visitor(first)
    assert post(http, f"/cases/{APPEAL}/recommendation").status_code == 303
    second = started()
    assert second.state.demo_copies.root != first.state.demo_copies.root
    assert "No recommendation yet" in page(visitor(second), f"/cases/{APPEAL}")


def test_adding_creating_and_settings_are_refused_and_every_page_has_the_banner():
    http = visitor(started())
    refused = [
        ("post", f"/cases/{APPEAL}/documents", {"files": {"file": ("a.txt", b"hello")}}),
        ("post", "/cases/case-20990101-000000-zzzz/documents", {"data": {"x": "y"}}),
        ("post", "/cases/new", {"data": {"member_name": "A"}}),
        ("get", "/cases/new", {}),
        ("get", "/settings", {}),
        ("post", "/settings", {"data": {"api_key": "sk-" + "x" * 20}}),
        ("post", "/settings/signer", {"data": {"sender_name": "A"}}),
    ]
    for method, path, kwargs in refused:
        reply = getattr(http, method)(path, **kwargs)
        assert reply.status_code == 403, path
        text = html.unescape(reply.text)
        assert "the demo uses invented cases only" in text.lower(), path
        assert BANNER in text, path
    assert len(list((DEMO_DIR / APPEAL / "documents").iterdir())) == 2
    cases = http.get("/").text
    assert "/cases/new" not in cases and "/settings" not in cases
    assert "Add a document" not in http.get(f"/cases/{APPEAL}").text
    for path in ("/", f"/cases/{APPEAL}", "/cases/case-20990101-000000-zzzz"):
        assert BANNER in page(http, path), path
    post(http, f"/cases/{APPEAL}/recommendation")
    post(http, f"/cases/{APPEAL}/letter")
    post(
        http,
        f"/cases/{APPEAL}/letter/approve",
        sha256=sha_on(page(http, f"/cases/{APPEAL}")),
        by="Dr A",
        confirm="yes",
    )
    assert BANNER in page(http, f"/cases/{APPEAL}/letter/print")


def test_recommendation_letter_edit_approve_download_and_print_work_on_the_copy():
    app = started()
    http, other = visitor(app), visitor(app)
    path = f"/cases/{APPEAL}"
    assert http.get(f"{path}/letter.txt").status_code == 409
    assert post(http, f"{path}/letter").headers["location"] == path
    shown = page(http, path)
    assert "Status: <strong>Draft</strong>" in shown
    assert "Drug Alpha was tried for 12 weeks without relief." in shown
    assert "Pharmacy fill history (would help with: the dates of each trial)" in shown
    edited = post(http, f"{path}/letter/edit", text="Dear plan, my edited letter.")
    assert edited.status_code == 200
    assert "Your edits are not checked against the documents." in html.unescape(edited.text)
    sha = sha_on(edited.text)
    assert sha == hashlib.sha256(b"Dear plan, my edited letter.").hexdigest()
    assert http.get(f"{path}/letter.txt").status_code == 409
    assert post(http, f"{path}/letter/approve", sha256=sha, by="Dr A").status_code == 400
    stale = post(http, f"{path}/letter/approve", sha256="0" * 64, by="Dr A", confirm="yes")
    assert stale.status_code == 400
    assert (
        post(http, f"{path}/letter/approve", sha256=sha, by="Dr A", confirm="yes").status_code
        == 303
    )
    assert "Approved and ready" in page(http, path)
    download = http.get(f"{path}/letter.txt")
    assert download.status_code == 200
    assert download.content == b"Dear plan, my edited letter."
    assert "attachment" in download.headers["content-disposition"]
    printed = page(http, f"{path}/letter/print")
    assert "Dear plan, my edited letter." in printed
    # None of it shows to another visitor, nor on the committed example.
    assert other.get(f"{path}/letter.txt").status_code == 409
    assert "Dear plan" not in page(other, path)
    assert not (DEMO_DIR / APPEAL / "letter.txt").exists()
    # The second case has no diagnosis: it gets no probability.
    assert post(http, f"/cases/{NOT_WORTH}/recommendation").status_code == 303
    second = " ".join(page(http, f"/cases/{NOT_WORTH}").split())
    assert "Not enough information" in second and "probability 0" not in second
    assert 'id="points"' not in second


def test_a_request_with_no_recorded_answer_says_so_and_changes_nothing(tmp_path, monkeypatch):
    empty = tmp_path / "recorded.json"
    empty.write_text("{}")
    monkeypatch.setattr(demo, "RECORDED", empty)
    app = started()
    http = visitor(app)
    path = f"/cases/{APPEAL}"
    for step in ("recommendation", "letter"):
        reply = post(http, f"{path}/{step}")
        assert reply.status_code == 400, step
        assert "This step has no recorded answer in the demo" in html.unescape(reply.text), step
    copy = next(iter(app.state.demo_copies.items.values())).path / "cases" / APPEAL
    assert not (copy / "recommendation.json").exists()
    assert not (copy / "letter.txt").exists()
    assert "No recommendation yet" in page(http, path)


TODAY = date(2027, 3, 10)


def due_text(day, days):
    """The deadline as the case page shows it: the date and the days left."""
    long = f"{day:%B} {day.day}, {day.year}"
    return f'<time datetime="{day.isoformat()}">{long}</time></strong><br>{days} days left'


def queue_entries():
    return json.loads((DEMO_DIR / demo.QUEUE).read_text(encoding="utf-8"))


def made_copy(tmp_path, monkeypatch, name="copy", day=TODAY):
    """One visitor's copy as `copy_cases` makes it, on a fixed day."""
    target = tmp_path / name
    monkeypatch.setattr(demo, "today", lambda: day)
    demo.copy_cases(target)
    return target


def count_adds(monkeypatch):
    added = []
    real = queue_db.Queue.add

    def spy(self, item):
        added.append(item.case_id)
        return real(self, item)

    monkeypatch.setattr(queue_db.Queue, "add", spy)
    return added


def test_the_demo_holds_24_invented_cases_in_every_state_but_closed(tmp_path, monkeypatch):
    entries = queue_entries()
    assert len(entries) == 24
    expected_keys = {f.name for f in fields(queue_db.Item)} - {"deadline"} | {"deadline_days"}
    for entry in entries:
        assert set(entry) == expected_keys, entry["case_id"]
        days = entry["deadline_days"]
        assert days is None or (isinstance(days, int) and not isinstance(days, bool))
    assert any(e["deadline_days"] is not None and e["deadline_days"] < 0 for e in entries)
    assert any(e["deadline_days"] is None for e in entries)
    ids = [e["case_id"] for e in entries]
    assert len(set(ids)) == 24
    assert {APPEAL, NOT_WORTH, MISSING} <= set(ids)
    folders = [p.name for p in DEMO_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")]
    assert sorted(folders) == sorted(ids)
    states = [e["state"] for e in entries]
    assert set(states) >= set(queue_db.STATES) - {queue_db.CLOSED}
    assert states.count(queue_db.REVIEW) >= 6
    documents = [p for p in DEMO_DIR.rglob("*.txt") if p.parent.name == "documents"]
    assert len(documents) >= 24
    for path in documents:
        assert "INVENTED EXAMPLE" in path.read_text(encoding="utf-8"), path
    # Every letter a visitor reads beside its documents says it too.
    letters = list(DEMO_DIR.glob("*/letter.txt"))
    assert len(letters) >= states.count(queue_db.REVIEW) + states.count(queue_db.APPROVED)
    for path in letters:
        assert "INVENTED EXAMPLE" in path.read_text(encoding="utf-8"), path
    # No database file is committed: each visitor's is made when the copy is made.
    assert not [p for p in DEMO_DIR.rglob("*") if p.suffix in (".db", ".sqlite", ".db-wal")]
    added = count_adds(monkeypatch)
    target = made_copy(tmp_path, monkeypatch)
    assert added == ids
    counts = queue_db.Queue(target).counts()
    assert sum(counts.values()) == 24
    for state in queue_db.STATES:
        assert counts[state] == states.count(state), state
    assert counts[queue_db.CLOSED] == 0
    # The pages read the copy's queue: nothing adopts a case folder on the way.
    adopted = []
    monkeypatch.setattr(queue_view, "adopt", lambda *a: adopted.append(a))
    monkeypatch.setattr(queue_view, "adopt_new", lambda *a: adopted.append(a))
    review = page(visitor(started()), "/")
    assert f"To review ({states.count(queue_db.REVIEW)})" in review
    assert adopted == []


def test_every_review_case_holds_documents_a_recommendation_and_a_sourced_letter(
    tmp_path, monkeypatch
):
    target = made_copy(tmp_path, monkeypatch)
    queue = queue_db.Queue(target)
    review = [e for e in queue_entries() if e["state"] == queue_db.REVIEW]
    assert len(review) >= 6
    for entry in review:
        folder = target / "cases" / entry["case_id"]
        documents = {
            p.name: p.read_text(encoding="utf-8") for p in (folder / "documents").glob("*.txt")
        }
        assert len(documents) == 2, entry["case_id"]
        for name, text in documents.items():
            assert "INVENTED EXAMPLE" in text
            assert (folder / "text" / f"{name}.txt").read_text(encoding="utf-8") == text
        recommendation = json.loads((folder / "recommendation.json").read_text(encoding="utf-8"))
        assert recommendation["answer"] == "appeal"
        assert recommendation["probability"] == entry["probability"]
        letter = (folder / "letter.txt").read_text(encoding="utf-8")
        claims = json.loads((folder / "letter.json").read_text(encoding="utf-8"))["claims"]
        assert len(claims) >= 2
        # Each quote of the letter is in its document word for word.
        citations.check(claims, documents)
        for claim in claims:
            assert claim["quote"] in documents[claim["document_id"]]
            assert f'(Source: {claim["document_id"]}, "{claim["quote"]}")' in letter
        # The checks of tests/draft/test_no_promises.py: no promise, and the review notice.
        lowered = " ".join(letter.lower().split())
        for phrase in citations.PROMISES:
            assert phrase not in lowered, phrase
        assert write.NOTICE in letter
        assert "needs a professional's review" in letter and "not medical advice" in letter
        assert queue.get(entry["case_id"]).state == queue_db.REVIEW


def test_deadlines_are_days_from_today_turned_into_dates_when_a_copy_is_made(tmp_path, monkeypatch):
    entries = {e["case_id"]: e for e in queue_entries()}
    # The committed files hold tokens, never a date.
    committed = DEMO_DIR / "case-20261201-090400-rv01" / "documents" / "rv01_denial_letter.txt"
    assert "{deadline}" in committed.read_text(encoding="utf-8")
    later_day = TODAY + timedelta(days=100)
    first = made_copy(tmp_path, monkeypatch, "first", TODAY)
    later = made_copy(tmp_path, monkeypatch, "later", later_day)
    for target, day in ((first, TODAY), (later, later_day)):
        queue = queue_db.Queue(target)
        checked = 0
        for case_id, entry in entries.items():
            item = queue.get(case_id)
            days = entry["deadline_days"]
            assert item.deadline == (None if days is None else day + timedelta(days=days))
            folder = target / "cases" / case_id
            for path in folder.rglob("*"):
                if path.is_file() and path.suffix in (".txt", ".json"):
                    body = path.read_text(encoding="utf-8")
                    assert "{deadline}" not in body and "{today}" not in body, path
            if entry["state"] != queue_db.REVIEW or days is None:
                continue
            due = (day + timedelta(days=days)).isoformat()
            letter = (folder / "letter.txt").read_text(encoding="utf-8")
            assert letter.startswith(day.isoformat() + "\n")
            assert f"Appeals must be filed by {due}." in letter
            documents = {
                p.name: p.read_text(encoding="utf-8") for p in (folder / "documents").glob("*.txt")
            }
            assert due in "".join(documents.values())
            claims = json.loads((folder / "letter.json").read_text(encoding="utf-8"))["claims"]
            citations.check(claims, documents)  # the quote of the date still matches
            facts = json.loads((folder / "letter_facts.json").read_text(encoding="utf-8"))
            assert facts["deadline"] == due and due in facts["deadline_quote"]
            checked += 1
        assert checked >= 6
    # A past deadline shows outside review; no letter to approve is already out of date.
    assert queue_db.Queue(first).get("case-20261201-092200-na02").deadline < TODAY
    for case_id, entry in entries.items():
        if entry["state"] == queue_db.REVIEW and entry["deadline_days"] is not None:
            assert queue_db.Queue(first).get(case_id).deadline >= TODAY, case_id
    one = (first / "cases" / "case-20261201-090500-rv02" / "letter.txt").read_text()
    two = (later / "cases" / "case-20261201-090500-rv02" / "letter.txt").read_text()
    assert one != two
    # The three first cases hold no date: their recorded answers still match their requests.
    recorded = json.loads((DEMO_DIR / demo.RECORDED).read_text(encoding="utf-8"))
    for case_id in (APPEAL, NOT_WORTH, MISSING):
        copied = {
            p.name: p.read_text(encoding="utf-8")
            for p in sorted((later / "cases" / case_id / "documents").glob("*.txt"))
        }
        assert copied == documents_of(case_id)
        assert demo.request_key(write.build_request(copied)) in recorded
        assert "{" not in "".join(copied.values())


def test_a_visitor_arriving_on_a_later_day_gets_deadlines_counted_from_that_day():
    day = [TODAY]
    app = create_app(demo=True, allowed_hosts=["127.0.0.1"], today=lambda: day[0])
    entries = {e["case_id"]: e for e in queue_entries()}
    case_id = "case-20261201-090500-rv02"
    days = entries[case_id]["deadline_days"]
    assert days is not None
    first = visitor(app)
    assert due_text(TODAY + timedelta(days=days), days) in page(
        first, f"/cases/{case_id}"
    )
    day[0] = TODAY + timedelta(days=50)
    # The first visitor keeps the copy made on the first day; the next one gets a new copy.
    assert (TODAY + timedelta(days=days)).isoformat() in page(first, f"/cases/{case_id}")
    second = visitor(app)
    text = page(second, f"/cases/{case_id}")
    assert (day[0] + timedelta(days=days)).isoformat() in text
    assert f"<br>{days} days left" in text
    assert (TODAY + timedelta(days=days)).isoformat() not in text
    assert f"Appeals must be filed by {(day[0] + timedelta(days=days)).isoformat()}." in text


def test_each_copy_reads_the_examples_folder_as_it_is_when_the_copy_is_made(tmp_path, monkeypatch):
    source = tmp_path / "examples"
    shutil.copytree(DEMO_DIR, source)
    entries = queue_entries()
    case_id = "case-20261201-090500-rv02"
    [entry] = [e for e in entries if e["case_id"] == case_id]
    assert entry["deadline_days"] != 44
    entry["deadline_days"] = 44
    (source / demo.QUEUE).write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setattr(demo, "DEMO_DIR", source)
    app = create_app(demo=True, allowed_hosts=["127.0.0.1"], today=lambda: TODAY)
    text = page(visitor(app), f"/cases/{case_id}")
    due = TODAY + timedelta(days=44)
    assert due_text(due, 44) in text
    assert f"Appeals must be filed by {due.isoformat()}." in text


def test_a_visitors_approval_edit_and_close_never_show_to_another_visitor(monkeypatch):
    added = count_adds(monkeypatch)
    app = started()
    one, two = visitor(app), visitor(app)
    assert page(one, "/") and page(two, "/")
    assert len(added) == 48  # each copy makes its own queue from queue.json
    review = [e["case_id"] for e in queue_entries() if e["state"] == queue_db.REVIEW]
    assert len(review) >= 6
    approved_id, edited_id, closed_id = review[0], review[1], review[2]
    before = two.get("/queue.csv?tab=review").text
    sha = sha_on(page(one, f"/cases/{approved_id}"))
    approving = post(
        one, f"/cases/{approved_id}/letter/approve", sha256=sha, by="Dr A", confirm="yes"
    )
    assert approving.status_code == 303
    assert post(one, f"/cases/{edited_id}/letter/edit", text="My own words.").status_code == 200
    closing = post(one, f"/cases/{closed_id}/close", state="review", reason="Invented reason.")
    assert closing.status_code == 303
    mine = one.get("/queue.csv?tab=review").text
    assert mine != before and approved_id not in mine and closed_id not in mine
    assert approved_id in one.get("/queue.csv?tab=approved").text
    assert closed_id in one.get("/queue.csv?tab=closed").text
    assert "My own words." in page(one, f"/cases/{edited_id}")
    # The other visitor sees the queue as it was made, and the letters as they were.
    assert two.get("/queue.csv?tab=review").text == before
    assert approved_id not in two.get("/queue.csv?tab=approved").text
    assert closed_id not in two.get("/queue.csv?tab=closed").text
    assert "Status: <strong>Draft</strong>" in page(two, f"/cases/{approved_id}")
    assert "My own words." not in page(two, f"/cases/{edited_id}")
    assert two.get(f"/cases/{approved_id}/letter.txt").status_code == 409
    assert one.get(f"/cases/{approved_id}/letter.txt").status_code == 200
    # The committed examples are never written.
    assert not (DEMO_DIR / approved_id / "approval.log").exists()
    assert not list(DEMO_DIR.rglob("*.db"))


def test_the_limits_of_a_copy_hold_with_a_queue_in_it(monkeypatch):
    assert demo.MAX_COPIES == 200 and demo.LIFETIME_SECONDS == 60 * 60
    now = [1000.0]
    monkeypatch.setattr(demo, "clock", lambda: now[0])
    app = started()
    copies = app.state.demo_copies
    visitor(app).get("/")
    [home] = [c.path for c in copies.items.values()]
    assert (home / queue_db.DB_NAME).exists()
    now[0] += 60 * 60
    visitor(app).get("/")
    # The first copy, its queue and its letters are removed after the hour.
    assert not home.exists()
    assert len(copies.items) == 1


def test_the_queue_pages_and_the_case_actions_work_and_the_closed_ones_say_why():
    http = visitor(started())
    entries = queue_entries()
    review = [e for e in entries if e["state"] == queue_db.REVIEW]
    # The default tab lists the most urgent case first: the nearest deadline, still to come.
    urgent = min(review, key=lambda e: 10**6 if e["deadline_days"] is None else e["deadline_days"])
    assert urgent["deadline_days"] >= 0
    front = page(http, "/")
    for entry in review:
        if entry is not urgent:
            assert front.index(f"/cases/{urgent['case_id']}") < front.index(
                f"/cases/{entry['case_id']}"
            )
    for key, _label, states in queue_view.TABS:
        shown = page(http, f"/?tab={key}")
        assert BANNER in shown
        for entry in entries:
            assert (f"/cases/{entry['case_id']}" in shown) == (entry["state"] in states), key
        csv = http.get(f"/queue.csv?tab={key}")
        assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    case_id = urgent["case_id"]
    path = f"/cases/{case_id}"
    shown = page(http, path)
    assert BANNER in shown
    # The letter is beside the documents it quotes.
    assert "Appeals must be filed by" in shown and "INVENTED EXAMPLE" in shown
    edited = post(http, f"{path}/letter/edit", text="Dear plan, a short invented letter.")
    assert edited.status_code == 200
    sha = sha_on(edited.text)
    approving = post(http, f"{path}/letter/approve", sha256=sha, by="Dr A", confirm="yes")
    assert approving.status_code == 303
    assert "Approved and ready" in page(http, path)
    assert http.get(f"{path}/letter.txt").content == b"Dear plan, a short invented letter."
    assert "a short invented letter" in page(http, f"{path}/letter/print")
    assert case_id in http.get("/queue.csv?tab=approved").text
    other = review[1]["case_id"]
    assert (
        post(http, f"/cases/{other}/close", state="review", reason="Invented.").status_code == 303
    )
    assert other in http.get("/queue.csv?tab=closed").text
    assert post(http, f"/cases/{other}/reopen", state="closed").status_code == 303
    assert other in http.get("/queue.csv?tab=needs_person").text
    # What the demo closes answers 403 with the page that says why, and writes nothing.
    closed = [
        ("post", f"{path}/prepare", {"data": {"state": "needs_person"}}),
        ("post", f"/cases/{APPEAL}/prepare", {"data": {"state": "needs_person"}}),
        ("post", f"{path}/fields", {"data": {"member_name": "Someone Else"}}),
        ("post", f"{path}/documents", {"files": {"file": ("a.txt", b"hello")}}),
        ("post", "/cases/new", {"data": {"member_name": "A"}}),
        ("get", "/cases/new", {}),
        ("get", "/settings", {}),
        ("post", "/settings/queue", {"data": {"daily_limit_usd": "1"}}),
    ]
    for method, target, kwargs in closed:
        reply = getattr(http, method)(target, **kwargs)
        assert reply.status_code == 403, target
        text = html.unescape(reply.text)
        assert "the demo uses invented cases only" in text.lower(), target
        assert BANNER in text, target
    assert "Someone Else" not in page(http, path)
    assert "Prepare" not in page(http, f"/cases/{APPEAL}")
    assert BANNER in page(http, "/cases/case-20990101-000000-zzzz")


def test_the_demo_prepares_nothing_and_says_the_cases_were_prepared_beforehand():
    app = started()
    http = visitor(app)
    text = page(http, "/")
    assert demo.PREPARED in text
    assert "No program is preparing" not in text and "worker" not in text.lower()
    assert "No API key" not in text
    for tab in ("review", "needs_person", "preparing"):
        assert "No program is preparing" not in page(http, f"/?tab={tab}")
    assert [t.name for t in threading.enumerate() if "worker" in t.name.lower()] == []
    [home] = [c.path for c in app.state.demo_copies.items.values()]
    con = sqlite3.connect(home / queue_db.DB_NAME)
    try:
        # No lease was taken and no model call was paid for: no worker ran.
        assert con.execute("SELECT COUNT(*) FROM lease").fetchone() == (0,)
        assert con.execute("SELECT COUNT(*) FROM spend").fetchone() == (0,)
    finally:
        con.close()
    # The network, the key and the model client are refused for every test of this file.
    with pytest.raises(AssertionError):
        llm_client.make()
    with pytest.raises(AssertionError):
        socket.socket().connect(("127.0.0.1", 9))


def test_a_copy_that_cannot_be_made_gives_the_503_page_and_leaves_nothing(monkeypatch):
    app = started()
    copies = app.state.demo_copies
    monkeypatch.setattr(demo.Queue, "add", lambda self, item: False)
    reply = visitor(app).get("/")
    assert reply.status_code == 503
    text = html.unescape(reply.text)
    assert demo.UNAVAILABLE_TEXT in text and BANNER in text
    assert "set-cookie" not in reply.headers
    assert copies.count() == 0 and list(copies.root.iterdir()) == []
    monkeypatch.undo()
    assert visitor(app).get("/").status_code == 200
    assert copies.count() == 1
