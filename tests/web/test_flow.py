import html
import importlib.util
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from denial_appeals.web import settings as web_settings
from denial_appeals.web.app import create_app
from denial_appeals.web.store import Store

ORIGIN = "http://127.0.0.1:8000"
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


def start(tmp_path, model, key=True, sender=True):
    if key:
        web_settings.set_api_key(tmp_path, "k-synthetic")
    if sender:
        web_settings.set_sender(tmp_path, SENDER)
    http = TestClient(
        create_app(tmp_path, model=model), base_url=ORIGIN, headers={"origin": ORIGIN}
    )
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    return http, made.headers["location"].rsplit("/", 1)[1]


def add(http, case_id, name, data=b"synthetic"):
    return http.post(f"/cases/{case_id}/documents", files={"file": (name, data)})


def page(http, case_id):
    return html.unescape(http.get(f"/cases/{case_id}").text)


def add_both(http, case_id):
    assert add(http, case_id, "denial.txt", f"Denial\n{fake.DENIAL}\n".encode()).status_code == 200
    assert add(http, case_id, "note.txt", f"Note\n{fake.NOTE}\n".encode()).status_code == 200


def test_a_document_is_read_stored_as_text_and_shown_beside_its_name(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    model.read_text = "TEXT READ FROM THE PHOTO"
    shot = add(http, case_id, "shot.png", b"\x89PNG synthetic")
    assert shot.status_code == 200
    assert model.kinds() == ["read"]
    assert (tmp_path / "cases" / case_id / "text" / "shot.png.txt").read_text() == (
        "TEXT READ FROM THE PHOTO"
    )
    assert add(http, case_id, "note.txt", b"Plain note text").status_code == 200
    assert model.kinds() == ["read"]
    assert (tmp_path / "cases" / case_id / "text" / "note.txt.txt").read_text() == "Plain note text"
    shown = page(http, case_id)
    assert shown.index("shot.png") < shown.index("TEXT READ FROM THE PHOTO")
    assert shown.index("note.txt") < shown.index("Plain note text")
    assert Store(tmp_path).texts(case_id) == {
        "shot.png": "TEXT READ FROM THE PHOTO",
        "note.txt": "Plain note text",
    }


def test_a_refused_file_shows_the_reason_and_stores_nothing(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    bad = add(http, case_id, "malware.exe", b"MZ")
    assert bad.status_code == 400
    assert "only .txt, .pdf, .jpg, .jpeg and .png files can be read" in html.unescape(bad.text)
    model.fail.add("read")
    broken = add(http, case_id, "shot.png", b"\x89PNG synthetic")
    assert broken.status_code == 400 and "could not read" in broken.text.lower()
    assert "secret-detail" not in broken.text
    assert model.kinds() == ["read"]
    case = tmp_path / "cases" / case_id
    assert Store(tmp_path).documents(case_id) == []
    assert not (case / "text").exists()


def test_with_no_api_key_the_page_says_so_and_no_model_is_called(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model, key=False)
    for name in ("note.txt", "shot.png"):
        shown = add(http, case_id, name, b"\x89PNG synthetic")
        assert shown.status_code == 400
        assert "Set your Anthropic API key in Settings" in shown.text
    for route in ("recommendation", "letter"):
        shown = http.post(f"/cases/{case_id}/{route}")
        assert "Set your Anthropic API key in Settings" in shown.text
    assert model.calls == []
    assert Store(tmp_path).documents(case_id) == []


def test_the_letter_is_written_from_the_documents_and_lists_recommended_ones(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    add_both(http, case_id)
    done = http.post(f"/cases/{case_id}/letter", follow_redirects=False)
    assert done.status_code == 303
    draft_calls = [kw for kind, kw in model.calls if kind == "draft"]
    assert len(draft_calls) == 1
    body = draft_calls[0]["messages"][0]["content"]
    assert 'id="denial.txt"' in body and 'id="note.txt"' in body and fake.NOTE in body
    letter = (tmp_path / "cases" / case_id / "letter.txt").read_text()
    assert "Pat Example" in letter and "Example Plan Appeals Department" in letter
    assert "CLM-0001" in letter and "Drug Zeta" in letter
    assert "Dr Sender\nPharmacist\nExample Clinic" in letter
    assert f'(Source: note.txt, "{fake.NOTE}")' in letter
    assert "Pharmacy fill history" not in letter
    shown = page(http, case_id)
    assert "Pharmacy fill history" in shown and "the dates of each trial" in shown


def test_missing_documents_are_listed_and_no_letter_is_written(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    add_both(http, case_id)
    model.draft_data = {
        "claims": [],
        "missing_documents": [{"document": "Prior authorization form", "needed_for": "the reason"}],
        "recommended_documents": [],
    }
    shown = http.post(f"/cases/{case_id}/letter")
    assert shown.status_code == 200
    text = html.unescape(shown.text)
    assert "Prior authorization form" in text and "the reason" in text
    assert not (tmp_path / "cases" / case_id / "letter.txt").exists()
    assert "Prior authorization form" not in page(http, case_id)


def test_a_letter_asks_for_the_sender_first_and_calls_no_model(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model, sender=False)
    add_both(http, case_id)
    before = len(model.calls)
    shown = http.post(f"/cases/{case_id}/letter")
    assert shown.status_code == 400
    assert "sender's name, role and clinic in Settings" in html.unescape(shown.text)
    assert len(model.calls) == before
    assert not (tmp_path / "cases" / case_id / "letter.txt").exists()
    partial = http.post("/settings/signer", data={**SENDER, "clinic_name": " "})
    assert partial.status_code == 400
    assert web_settings.sender(tmp_path) is None


def test_a_failed_letter_step_shows_its_reason_and_keeps_what_was_stored(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    add_both(http, case_id)
    assert http.post(f"/cases/{case_id}/letter", follow_redirects=False).status_code == 303
    path = tmp_path / "cases" / case_id / "letter.txt"
    first = path.read_bytes()
    model.fail.add("draft")
    failed = http.post(f"/cases/{case_id}/letter")
    assert failed.status_code == 400 and "No letter: no draft: RuntimeError" in failed.text
    assert path.read_bytes() == first
    assert [p.name for p in path.parent.iterdir() if p.name.startswith(".tmp")] == []


def test_the_letter_is_in_an_editable_text_area_and_an_edit_is_stored(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    add_both(http, case_id)
    http.post(f"/cases/{case_id}/letter")
    path = tmp_path / "cases" / case_id / "letter.txt"
    letter = path.read_text()
    shown = page(http, case_id)
    start_at = shown.index("<textarea")
    area = shown[start_at : shown.index("</textarea>")]
    assert area.endswith(letter) and 'name="text"' in area
    assert "Your edits are not checked against the documents." not in shown
    edited = letter.replace("Dear Appeals Reviewer,", "Dear Reviewer,")
    assert edited != letter
    saved = http.post(f"/cases/{case_id}/letter/edit", data={"text": edited.replace("\n", "\r\n")})
    assert saved.status_code == 200
    assert "Your edits are not checked against the documents." in saved.text
    assert path.read_text() == edited
    empty = http.post(f"/cases/{case_id}/letter/edit", data={"text": "  "})
    assert empty.status_code == 400 and path.read_text() == edited
