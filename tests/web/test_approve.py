import hashlib
import html
import importlib.util
import re
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from denial_appeals.approval import log as approval_log
from denial_appeals.approval import state
from denial_appeals.web import settings as web_settings
from denial_appeals.web.app import create_app

ORIGIN = "http://127.0.0.1:8000"
FIELDS = {
    "member_name": "Pat Example",
    "plan_name": "Example Plan",
    "claim_number": "CLM-0001",
    "service": "Drug Zeta",
    "age_range": "41 to 50",
}
SENDER = {"sender_name": "Dr Sender", "sender_role": "Pharmacist", "clinic_name": "Example Clinic"}
BOX = "I have read this exact letter and I approve it"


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


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def letter_case(tmp_path):
    """A case with a written letter: the page client, the case id, the letter and log paths."""
    web_settings.set_api_key(tmp_path, "k-synthetic")
    web_settings.set_sender(tmp_path, SENDER)
    model = fake.FakeModel()
    http = TestClient(
        create_app(tmp_path, model=model), base_url=ORIGIN, headers={"origin": ORIGIN}
    )
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    case_id = made.headers["location"].rsplit("/", 1)[1]
    for name, body in (("denial.txt", fake.DENIAL), ("note.txt", fake.NOTE)):
        http.post(f"/cases/{case_id}/documents", files={"file": (name, body.encode())})
    assert http.post(f"/cases/{case_id}/letter", follow_redirects=False).status_code == 303
    case = tmp_path / "cases" / case_id
    return http, case_id, case / "letter.txt", case / "approval.log"


def shown_sha(http, case_id):
    page = http.get(f"/cases/{case_id}").text
    return re.search(r'name="sha256" value="([0-9a-f]{64})"', page).group(1)


def approve_post(http, case_id, **over):
    data = {"sha256": shown_sha(http, case_id), "by": "Dr Sender", "confirm": "yes"}
    data.update(over)
    data = {k: v for k, v in data.items() if v is not None}
    return http.post(f"/cases/{case_id}/letter/approve", data=data, follow_redirects=False)


# criterion 5: state.approve


def test_state_approve_records_only_for_the_current_hash_and_a_name(tmp_path):
    draft, log = tmp_path / "letter.txt", tmp_path / "log"
    draft.write_bytes(b"the letter\n")
    entry = state.approve(draft, log, "Dr Sender", sha(b"the letter\n"))
    assert entry["event"] == "approved" and entry["by"] == "Dr Sender"
    assert state.status(draft, log) == state.READY
    assert len(approval_log.read(log)) == 1
    log.unlink()
    for by, shown in [
        ("", sha(b"the letter\n")),
        ("   ", sha(b"the letter\n")),
        ("Dr Sender", sha(b"another letter\n")),
        ("Dr Sender", ""),
        ("Dr Sender", sha(b"the letter\n")[:-1]),
    ]:
        with pytest.raises(state.NotApproved):
            state.approve(draft, log, by, shown)
        assert not log.exists()
    draft.write_bytes(b"the letter, edited\n")
    with pytest.raises(state.NotApproved):
        state.approve(draft, log, "Dr Sender", sha(b"the letter\n"))
    assert not log.exists()


def test_the_approve_form_holds_the_hash_a_name_field_and_the_box(tmp_path):
    http, case_id, letter, _log = letter_case(tmp_path)
    page = http.get(f"/cases/{case_id}").text
    assert shown_sha(http, case_id) == sha(letter.read_bytes())
    assert 'name="by"' in page and 'type="checkbox" name="confirm"' in page
    assert BOX in html.unescape(page)


def test_the_page_refuses_a_post_without_the_box_a_name_or_the_current_hash(tmp_path):
    http, case_id, letter, log = letter_case(tmp_path)
    good = shown_sha(http, case_id)
    for over in (
        {"confirm": None},
        {"confirm": "no"},
        {"by": None},
        {"by": "   "},
        {"sha256": None},
        {"sha256": sha(b"a letter that was never shown")},
        {"sha256": good[:-1]},
    ):
        refused = approve_post(http, case_id, **over)
        assert refused.status_code == 400, over
        assert not log.exists(), over
    letter.write_text(letter.read_text() + "One more line.\n")
    stale = approve_post(http, case_id, sha256=good)
    assert stale.status_code == 400 and "Not approved" in stale.text
    assert not log.exists()
    assert state.status(letter, log) == state.DRAFT
    ok = approve_post(http, case_id)
    assert ok.status_code == 303
    assert approval_log.read(log)[-1]["sha256"] == sha(letter.read_bytes())
    assert approval_log.read(log)[-1]["by"] == "Dr Sender"


def test_an_altered_log_refuses_the_approval_and_the_download(tmp_path):
    http, case_id, _letter, log = letter_case(tmp_path)
    assert approve_post(http, case_id).status_code == 303
    lines = log.read_bytes().splitlines()
    log.write_bytes(lines[0].replace(b"Dr Sender", b"Someone") + b"\n" + lines[0] + b"\n")
    assert http.get(f"/cases/{case_id}/letter.txt").status_code == 409
    again = approve_post(http, case_id)
    assert again.status_code == 400 and "Not approved" in again.text


# criterion 6: states, download and print


def test_approval_makes_it_ready_and_an_edit_brings_back_draft(tmp_path):
    http, case_id, letter, log = letter_case(tmp_path)
    before = html.unescape(http.get(f"/cases/{case_id}").text)
    assert "Status: <strong>Draft</strong>" in before
    assert "Approved and ready" not in before
    assert approve_post(http, case_id).status_code == 303
    assert state.status(letter, log) == state.READY
    ready = http.get(f"/cases/{case_id}").text
    assert "Status: <strong>Approved and ready</strong>" in ready
    edited = letter.read_text().replace("Dear Appeals Reviewer,", "Dear Reviewer,")
    saved = http.post(f"/cases/{case_id}/letter/edit", data={"text": edited})
    assert saved.status_code == 200
    assert state.status(letter, log) == state.DRAFT
    assert "Status: <strong>Draft</strong>" in saved.text
    assert "Approved and ready" not in saved.text
    assert [e["event"] for e in approval_log.read(log)] == ["approved", "changed"]


def test_download_and_print_answer_only_for_the_approved_bytes(tmp_path):
    http, case_id, letter, _log = letter_case(tmp_path)
    for route in ("letter.txt", "letter/print"):
        assert http.get(f"/cases/{case_id}/{route}").status_code == 409
    approved = letter.read_bytes()
    assert approve_post(http, case_id).status_code == 303
    got = http.get(f"/cases/{case_id}/letter.txt")
    assert got.status_code == 200 and got.content == approved
    assert "attachment" in got.headers["content-disposition"]
    printed = http.get(f"/cases/{case_id}/letter/print")
    assert printed.status_code == 200
    assert html.unescape(printed.text).count(approved.decode().strip()) == 1
    letter.write_bytes(approved + b"changed behind the page's back\n")
    for route in ("letter.txt", "letter/print"):
        assert http.get(f"/cases/{case_id}/{route}").status_code == 409
    letter.write_bytes(approved)
    assert http.get(f"/cases/{case_id}/letter.txt").content == approved
    assert http.get("/cases/case-20240101-000000-abcd/letter.txt").status_code == 404


def test_no_page_or_route_sends_the_letter_anywhere(tmp_path):
    http, case_id, _letter, _log = letter_case(tmp_path)
    assert approve_post(http, case_id).status_code == 303
    page = http.get(f"/cases/{case_id}").text
    assert "Approved and ready" in page
    assert "mailto:" not in page and 'action="http' not in page
    routes = {(m, r.path) for r in http.app.routes for m in getattr(r, "methods", ())}
    assert not [p for _, p in routes if re.search(r"send|email|mail|fax|submit", p)]
