import ast
import asyncio
import json
import os
import re
import socket
import sys
import types
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from denial_appeals.llm import client
from denial_appeals.queue import db as queue_db
from denial_appeals.queue.db import Queue
from denial_appeals.web import __main__ as web_main
from denial_appeals.web import app as app_module
from denial_appeals.web import settings as web_settings
from denial_appeals.web import store as store_module
from denial_appeals.web.app import create_app
from denial_appeals.web.store import Refused, Store

ID = re.compile(r"^case-[0-9]{8}-[0-9]{6}-[a-z0-9]{4}$")
FIELDS = {
    "member_name": "Pat Example",
    "plan_name": "Example Plan",
    "claim_number": "CLM-0001",
    "service": "MRI of the knee",
    "age_range": "41 to 50",
}
NOTICE = (
    "Documents you add are sent to the Anthropic API to be read. Do not add real patient "
    "information unless your organization has its own agreement with Anthropic that covers it "
    "(a business associate agreement)."
)
WEB = Path(web_main.__file__).parent
ORIGIN = "http://127.0.0.1:8000"


def local_client(home):
    """A client the way a browser on this machine reaches the app: its host, its origin."""
    web_settings.set_api_key(
        home, "k-synthetic"
    )  # adding a document needs a key; a .txt calls no model
    return TestClient(create_app(home), base_url=ORIGIN, headers={"origin": ORIGIN})


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("the tests of this card use no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_tests_run_with_no_network():
    with pytest.raises(AssertionError, match="no network"):
        socket.socket().connect(("127.0.0.1", 9))


def test_serve_defaults_and_overrides():
    calls = []

    def fake(app, **kwargs):
        calls.append((app, kwargs))

    web_main.main([], serve=fake)
    assert len(calls) == 1
    assert calls[0][1] == {"host": "127.0.0.1", "port": 8000}
    assert hasattr(calls[0][0], "router")
    web_main.main(["--host", "0.0.0.0", "--port", "9001"], serve=fake)
    assert len(calls) == 2
    assert calls[1][1] == {"host": "0.0.0.0", "port": 9001}


def test_store_keeps_case_json(tmp_path):
    store = Store(tmp_path)
    case_id = store.new_case(dict(FIELDS))
    assert ID.fullmatch(case_id)
    data = json.loads((tmp_path / "cases" / case_id / "case.json").read_text())
    assert set(data) == set(FIELDS) | {"created"}
    assert data["member_name"] == "Pat Example"
    assert list((tmp_path / "cases" / case_id).glob(".tmp-*")) == []


def test_store_refuses_bad_fields_and_ids(tmp_path):
    store = Store(tmp_path)
    for key in FIELDS:
        missing = dict(FIELDS)
        del missing[key]
        with pytest.raises(Refused):
            store.new_case(missing)
    for age in ("5", "65", "0 to 11", ""):
        with pytest.raises(Refused):
            store.new_case({**FIELDS, "age_range": age})
    with pytest.raises(Refused):
        store.new_case({**FIELDS, "service": "a\nb"})
    assert not (tmp_path / "cases").exists() or list((tmp_path / "cases").iterdir()) == []
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "case.json").write_text(json.dumps(FIELDS))
    with pytest.raises(Refused):
        store.case("../x")
    with pytest.raises(Refused):
        store.documents("../x")
    with pytest.raises(Refused):
        store.add_document("../x", "a.txt", b"data")
    assert not (tmp_path / "x" / "documents").exists()


def test_malformed_ids_are_404_on_every_page(tmp_path):
    http = local_client(tmp_path)
    case_id = make_case(http)
    for bad in ("..%2Fx", "case-1", "CASE-20260101-000000-abcd", case_id + "x"):
        assert http.get(f"/cases/{bad}").status_code == 404
        up = http.post(f"/cases/{bad}/documents", files={"file": ("a.txt", b"a", "text/plain")})
        assert up.status_code == 404
    assert Store(tmp_path).documents(case_id) == []


def test_named_app_refuses_a_rebound_host():
    served = TestClient(app_module.app, base_url="http://rebound.example:8000")
    assert served.get("/").status_code == 403
    assert TestClient(app_module.app, base_url=ORIGIN).get("/cases/new").status_code == 200
    # Starlette's own test host is served too, so `TestClient(app)` works without a base url.
    assert TestClient(app_module.app).get("/cases/new").status_code == 200


def test_failed_write_leaves_no_case(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "replace", boom)
    with pytest.raises(OSError):
        Store(tmp_path).new_case(dict(FIELDS))
    assert list((tmp_path / "cases").iterdir()) == []


def test_add_document_rules(tmp_path):
    store = Store(tmp_path)
    case_id = store.new_case(dict(FIELDS))
    assert store.add_document(case_id, "../../evil/b.txt", b"b") == "b.txt"
    assert (tmp_path / "cases" / case_id / "documents" / "b.txt").read_bytes() == b"b"
    store.add_document(case_id, "a.txt", b"a")
    assert store.documents(case_id) == ["a.txt", "b.txt"]
    for bad in ("", ".hidden", "dir/", "..", "x/.y"):
        with pytest.raises(Refused):
            store.add_document(case_id, bad, b"x")
    with pytest.raises(Refused):
        store.add_document(case_id, "a.txt", b"other")
    assert (tmp_path / "cases" / case_id / "documents" / "a.txt").read_bytes() == b"a"
    secret = tmp_path / "outside.txt"
    secret.write_text("keep")
    (tmp_path / "cases" / case_id / "documents" / "link.txt").symlink_to(secret)
    with pytest.raises(Refused):
        store.add_document(case_id, "link.txt", b"overwrite")
    assert secret.read_text() == "keep"
    assert not (tmp_path / "evil").exists()


def test_pages_flow(tmp_path):
    http = local_client(tmp_path)
    assert "No cases yet" in http.get("/").text
    assert 'name="member_name"' in http.get("/cases/new").text
    first = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    assert first.status_code == 303
    first_id = first.headers["location"].rsplit("/", 1)[1]
    second = http.post(
        "/cases/new", data={**FIELDS, "member_name": "Second Person"}, follow_redirects=False
    )
    second_id = second.headers["location"].rsplit("/", 1)[1]
    assert first_id != second_id
    # A case made by hand needs a person; the queue lists those in the order of `Queue.page`.
    listing = http.get("/?tab=needs_person").text
    in_order = [
        i.case_id for i in Queue(tmp_path).page([queue_db.NEEDS_PERSON], date.today(), 0, 50)
    ]
    assert sorted(in_order) == sorted([first_id, second_id])
    assert listing.index(in_order[0]) < listing.index(in_order[1])
    page = http.get(f"/cases/{first_id}")
    assert page.status_code == 200
    assert "Pat Example" in page.text and "MRI of the knee" in page.text
    up = http.post(
        f"/cases/{first_id}/documents",
        files={"file": ("denial.txt", b"synthetic", "text/plain")},
        follow_redirects=True,
    )
    assert up.status_code == 200 and "denial.txt" in up.text
    dup = http.post(
        f"/cases/{first_id}/documents", files={"file": ("denial.txt", b"again", "text/plain")}
    )
    assert dup.status_code == 400 and "already there" in dup.text
    assert http.get("/cases/case-20240101-000000-abcd").status_code == 404
    assert http.get("/cases/nonsense").status_code == 404
    assert http.post("/cases/nonsense/documents", files={"file": ("a", b"a")}).status_code == 404
    assert (
        http.post("/cases/case-20240101-000000-abcd/documents", files={"file": ("a", b"a")})
    ).status_code == 404
    bad = http.post("/cases/new", data={**FIELDS, "age_range": "99"})
    assert bad.status_code == 400
    assert "age range is not one of the listed values" in bad.text
    assert 'name="member_name"' in bad.text
    assert len(Store(tmp_path).cases()) == 2


def test_pages_escape_hostile_fields(tmp_path):
    http = local_client(tmp_path)
    hostile = "<script>alert(1)</script>"
    resp = http.post("/cases/new", data={**FIELDS, "service": hostile}, follow_redirects=True)
    assert hostile not in resp.text
    assert "&lt;script&gt;" in resp.text


def test_document_page_says_where_documents_go_before_the_form(tmp_path):
    http = local_client(tmp_path)
    resp = http.post("/cases/new", data=FIELDS, follow_redirects=True)
    text = resp.text
    assert NOTICE in text
    # The page has other forms (the letter, the close form); the warning stands before the one
    # that adds a document.
    upload = re.search(r'<form[^>]*action="[^"]*/documents"', text)
    assert upload is not None and text.index(NOTICE) < upload.start()
    assert text.index(NOTICE) < text.index('type="file"')


def test_llm_client_make_builds_anthropic(monkeypatch):
    seen = []

    class Fake:
        def __init__(self, api_key):
            seen.append(api_key)

    fake = types.ModuleType("anthropic")
    fake.Anthropic = Fake
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    assert isinstance(client.make("k-synthetic"), Fake)
    assert seen == ["k-synthetic"]
    source = ast.parse(Path(client.__file__).read_text())
    top = [n for n in source.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not any("anthropic" in ast.dump(n) for n in top)


def test_web_imports_no_anthropic():
    files = list(WEB.glob("*.py"))
    assert len(files) >= 5
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                assert all(a.name.split(".")[0] != "anthropic" for a in node.names), path
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "anthropic", path


def test_home_is_env_or_data_app(monkeypatch):
    monkeypatch.delenv("DENIAL_APPEALS_HOME", raising=False)
    assert store_module.default_home() == Path("data/app")
    monkeypatch.setenv("DENIAL_APPEALS_HOME", "/somewhere/else")
    assert store_module.default_home() == Path("/somewhere/else")
    gitignore = (Path(__file__).parents[2] / ".gitignore").read_text().splitlines()
    assert "/data/" in gitignore


def test_newest_case_first_even_when_files_disagree_with_the_clock(tmp_path, monkeypatch):
    stamps = iter(
        [
            datetime(2030, 1, 2, 3, 4, 5, 100000, tzinfo=UTC),
            datetime(2030, 1, 2, 3, 4, 5, 200000, tzinfo=UTC),
        ]
    )

    class Clock:
        @staticmethod
        def now(tz=None):
            return next(stamps)

    monkeypatch.setattr(store_module, "datetime", Clock)
    store = Store(tmp_path)
    older = store.new_case(dict(FIELDS))
    newer = store.new_case(dict(FIELDS))
    assert older[:20] == newer[:20]
    # A coarse file clock may give the newer case the older time: the order must not depend on it.
    os.utime(tmp_path / "cases" / newer / "case.json", ns=(1, 1))
    os.utime(tmp_path / "cases" / older / "case.json", ns=(2, 2))
    assert [c["id"] for c in store.cases()] == [newer, older]


def make_case(http):
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    assert made.status_code == 303
    return made.headers["location"].rsplit("/", 1)[1]


def test_named_app_serves_the_home_of_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path))
    http = TestClient(app_module.app)
    case_id = make_case(http)
    assert (tmp_path / "cases" / case_id / "case.json").is_file()
    assert case_id in http.get("/?tab=needs_person").text
    assert http.post("/settings", data={"api_key": "sk-test-1234"}).status_code == 200
    assert (tmp_path / "settings" / "api_key").is_file()


def test_other_host_is_refused(tmp_path):
    http = local_client(tmp_path)
    http.post("/cases/new", data=FIELDS)
    served = create_app(tmp_path, allowed_hosts=["127.0.0.1"])
    rebound = TestClient(served, base_url="http://rebound.example:8000")
    for path in ("/", "/settings", "/cases/new"):
        assert rebound.get(path).status_code == 403
    assert "Pat Example" not in rebound.get("/").text
    assert TestClient(served, base_url=ORIGIN).get("/").status_code == 200
    named = TestClient(served, base_url="http://localhost:8000")
    assert named.get("/").status_code == 200


def test_plain_client_can_use_every_page(tmp_path):
    """A client with no origin header and the test host, as a script or a test drives it."""
    web_settings.set_api_key(tmp_path, "k-synthetic")
    http = TestClient(create_app(tmp_path))
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    assert made.status_code == 303
    case_id = made.headers["location"].rsplit("/", 1)[1]
    up = http.post(
        f"/cases/{case_id}/documents",
        files={"upload": ("letter.txt", b"synthetic", "text/plain")},
    )
    assert up.status_code == 200 and "letter.txt" in up.text
    assert Store(tmp_path).documents(case_id) == ["letter.txt"]
    assert case_id in http.get("/?tab=needs_person").text


def test_host_given_to_serve_is_allowed():
    apps = []
    web_main.main(["--host", "192.0.2.7"], serve=lambda app, **kwargs: apps.append(app))
    assert len(apps) == 1
    assert TestClient(apps[0], base_url="http://192.0.2.7:8000").get("/").status_code == 200
    assert TestClient(apps[0], base_url="http://192.0.2.8:8000").get("/").status_code == 403


def test_post_from_another_site_changes_nothing(tmp_path):
    good = local_client(tmp_path)
    case_id = make_case(good)
    bare = TestClient(create_app(tmp_path), base_url=ORIGIN)
    upload = {"file": ("a.txt", b"a")}
    attempts = [
        {"origin": "http://evil.example"},
        {"origin": "null"},
        {"origin": "http://127.0.0.1:8001"},
        {"referer": "http://evil.example/page"},
        {"origin": ORIGIN, "sec-fetch-site": "cross-site"},
    ]
    for headers in attempts:
        made = bare.post("/cases/new", data=FIELDS, headers=headers)
        assert made.status_code == 403, headers
        added = bare.post(f"/cases/{case_id}/documents", files=upload, headers=headers)
        assert added.status_code == 403, headers
    assert len(Store(tmp_path).cases()) == 1
    assert Store(tmp_path).documents(case_id) == []
    # A browser that sends only a referrer from this site is let through.
    ok = bare.post(
        "/cases/new",
        data=FIELDS,
        headers={"referer": ORIGIN + "/cases/new"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert len(Store(tmp_path).cases()) == 2


def asgi_post(app, path, headers, chunks):
    """Send one request straight to the app, the way a server does; count the reads."""
    sent = []
    reads = []

    async def receive():
        reads.append(1)
        return next(chunks)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    return [m for m in sent if m["type"] == "http.response.start"], reads


def endless_chunks():
    while True:
        yield {"type": "http.request", "body": b"x" * 400, "more_body": True}


def test_oversized_upload_is_refused_before_it_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "UPLOAD_BODY_LIMIT", 1000)
    http = local_client(tmp_path)
    case_id = make_case(http)
    app = create_app(tmp_path)
    path = f"/cases/{case_id}/documents"
    base = {
        "host": "127.0.0.1:8000",
        "origin": ORIGIN,
        "content-type": "multipart/form-data; boundary=xyz",
    }

    starts, reads = asgi_post(app, path, {**base, "content-length": "1001"}, iter([]))
    assert [m["status"] for m in starts] == [413]
    assert reads == []

    starts, reads = asgi_post(app, path, base, endless_chunks())
    assert [m["status"] for m in starts] == [413]
    assert len(reads) == 3
    assert Store(tmp_path).documents(case_id) == []

    small = http.post(path, files={"file": ("ok.txt", b"fits")}, follow_redirects=False)
    assert small.status_code == 303
    big = http.post(path, files={"file": ("big.txt", b"x" * 2000)})
    assert big.status_code == 413
    assert Store(tmp_path).documents(case_id) == ["ok.txt"]


def test_oversized_form_is_refused(tmp_path):
    http = local_client(tmp_path)
    big = {**FIELDS, "service": "x" * (app_module.FORM_BODY_LIMIT + 1)}
    assert http.post("/cases/new", data=big).status_code == 413
    assert Store(tmp_path).cases() == []


def test_open_case_and_set_fields(tmp_path):
    store = Store(tmp_path)
    case_id = store.open_case({"member_name": "Pat Example"})
    case = store.case(case_id)
    assert case["member_name"] == "Pat Example"
    assert all(case[k] == "" for k in store_module.FIELDS if k != "member_name")
    store.set_fields(case_id, {"claim_number": "CLM-9", "age_range": "41 to 50"})
    case = store.case(case_id)
    assert case["claim_number"] == "CLM-9" and case["age_range"] == "41 to 50"
    assert case["member_name"] == "Pat Example" and case["created"]
    for bad in ({"service": "a\nb"}, {"service": "x" * 501}, {"age_range": "200"}):
        with pytest.raises(Refused):
            store.set_fields(case_id, bad)
        with pytest.raises(Refused):
            store.open_case(bad)
    assert store.case(case_id)["service"] == ""
    with pytest.raises(Refused):
        store.new_case({**FIELDS, "service": ""})
    with pytest.raises(Refused):
        store.set_fields("case-20261222-100000-zzzz", {"service": "x"})


def test_create_file_writes_only_when_there_is_none(tmp_path):
    store = Store(tmp_path)
    case_id = store.new_case(FIELDS)
    assert store.create_file(case_id, "letter.txt", b"first") is True
    assert store.create_file(case_id, "letter.txt", b"second") is False
    assert store.read_file(case_id, "letter.txt") == b"first"
    assert store.create_file(case_id, "text/a.txt", b"in a folder") is True
    assert store.read_file(case_id, "text/a.txt") == b"in a folder"
    assert (store.path(case_id, "letter.txt").stat().st_mode & 0o777) == 0o600
    # nothing is left beside the files: no temporary file stays after either call
    assert sorted(p.name for p in store.path(case_id, ".").iterdir()) == [
        "case.json",
        "documents",
        "letter.txt",
        "text",
    ]
    store.write_file(case_id, "letter.json", b"{}")
    assert store.create_file(case_id, "letter.json", b"[]") is False
    assert store.read_file(case_id, "letter.json") == b"{}"


def test_create_file_refuses_a_link_and_a_bad_case(tmp_path):
    store = Store(tmp_path)
    case_id = store.new_case(FIELDS)
    target = tmp_path / "elsewhere"
    target.write_bytes(b"outside")
    store.path(case_id, "letter.txt").symlink_to(target)
    with pytest.raises(Refused):
        store.create_file(case_id, "letter.txt", b"x")
    assert target.read_bytes() == b"outside"
    with pytest.raises(Refused):
        store.create_file("not-a-case", "letter.txt", b"x")
