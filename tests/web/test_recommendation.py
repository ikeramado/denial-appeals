import html
import importlib.util
import json
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from denial_appeals.agent import formula
from denial_appeals.facts.schema import Facts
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
SENTENCE = (
    "The probability is the chance of winning California's Independent Medical Review, not the "
    "chance that the plan accepts this letter."
)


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


def start(tmp_path, model):
    web_settings.set_api_key(tmp_path, "k-synthetic")
    http = TestClient(
        create_app(tmp_path, model=model), base_url=ORIGIN, headers={"origin": ORIGIN}
    )
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    case_id = made.headers["location"].rsplit("/", 1)[1]
    for name, body in (("denial.txt", fake.DENIAL), ("note.txt", fake.NOTE)):
        up = http.post(f"/cases/{case_id}/documents", files={"file": (name, body.encode())})
        assert up.status_code == 200
    return http, case_id


def test_the_recommendation_runs_both_steps_on_the_joined_texts_and_is_stored(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    done = http.post(f"/cases/{case_id}/recommendation", follow_redirects=False)
    assert done.status_code == 303
    assert model.kinds() == ["extract"]
    extract_body = model.calls[0][1]["messages"][0]["content"]
    first = f"Document: denial.txt\n{fake.DENIAL}"
    second = f"Document: note.txt\n{fake.NOTE}"
    assert first in extract_body and second in extract_body
    assert extract_body.index(first) < extract_body.index(second)
    stored = json.loads((tmp_path / "cases" / case_id / "recommendation.json").read_text())
    facts = Facts.from_dict({**stored["facts"], "case_id": case_id})
    assert facts.age_range == "41 to 50" and facts.diagnosis == "plaque psoriasis"
    want = formula.judge(facts)
    assert stored["answer"] == "appeal" and stored["probability"] == round(want.probability, 4)
    band = formula.band(want.probability)
    shown = html.unescape(http.get(f"/cases/{case_id}").text)
    assert "<strong>Appeal</strong>" in shown and f"{round(want.probability * 100)}%" in shown
    points = shown[shown.index('id="points"') :]
    for each in want.points:
        assert f"{each.text}</td><td>{each.points:+.2f}</td>" in points
    assert f"{want.start:+.2f}" in points
    assert f"Of {band['cases']} real cases" in shown and f"{band['won']} were won" in shown
    assert fake.DENIAL in shown and fake.NOTE in shown
    assert SENTENCE in shown


@pytest.mark.parametrize(
    "data, word, percent",
    [
        ({"diagnosis": "chronic back pain"}, "<strong>Low chance: you decide</strong>", "35%"),
        ({"diagnosis": None}, "<strong>Not enough information</strong>.", None),
    ],
)
def test_the_answer_is_shown_in_plain_words(tmp_path, data, word, percent):
    model = fake.FakeModel()
    model.extract_data |= {"prior_treatments": []} | data
    http, case_id = start(tmp_path, model)
    note = {"file": ("more.txt", b"The patient has chronic back pain.")}
    http.post(f"/cases/{case_id}/documents", files=note)
    http.post(f"/cases/{case_id}/recommendation")
    stored = json.loads((tmp_path / "cases" / case_id / "recommendation.json").read_text())
    shown = html.unescape(http.get(f"/cases/{case_id}").text)
    assert word in shown
    assert "Do not appeal" not in shown
    assert "person_decides" not in shown and "not_enough_information" not in shown
    if percent is None:  # too few facts: no number at all
        assert stored["probability"] is None and 'id="points"' not in shown
    else:
        assert f"probability {percent}" in shown and 'id="points"' in shown


def test_a_recommendation_stored_by_an_earlier_version_still_shows(tmp_path):
    http, case_id = start(tmp_path, fake.FakeModel())
    old = {"answer": "do_not_appeal", "probability": 0.2, "facts": {}, "prior_source": "Old rate"}
    (tmp_path / "cases" / case_id / "recommendation.json").write_text(json.dumps(old))
    shown = html.unescape(http.get(f"/cases/{case_id}").text)
    assert "Do not appeal" in shown and "20%" in shown and "Old rate" in shown


def test_a_failed_step_shows_its_reason_and_stores_nothing(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    model.fail.add("extract")
    failed = http.post(f"/cases/{case_id}/recommendation")
    assert failed.status_code == 400
    assert "No recommendation" in failed.text
    assert "secret-detail" not in failed.text
    assert not (tmp_path / "cases" / case_id / "recommendation.json").exists()
    assert "No recommendation yet." in http.get(f"/cases/{case_id}").text


def test_a_bad_answer_stores_nothing_and_keeps_the_earlier_one(tmp_path):
    model = fake.FakeModel()
    http, case_id = start(tmp_path, model)
    http.post(f"/cases/{case_id}/recommendation")
    path = tmp_path / "cases" / case_id / "recommendation.json"
    before = path.read_bytes()
    model.extract_data = "not the facts"
    failed = http.post(f"/cases/{case_id}/recommendation")
    assert failed.status_code == 400 and "No recommendation: " in failed.text
    assert path.read_bytes() == before


def test_a_case_with_no_document_has_no_text_to_judge(tmp_path):
    model = fake.FakeModel()
    web_settings.set_api_key(tmp_path, "k-synthetic")
    http = TestClient(
        create_app(tmp_path, model=model), base_url=ORIGIN, headers={"origin": ORIGIN}
    )
    made = http.post("/cases/new", data=FIELDS, follow_redirects=False)
    case_id = made.headers["location"].rsplit("/", 1)[1]
    shown = http.post(f"/cases/{case_id}/recommendation")
    assert shown.status_code == 400 and "Add a document first" in shown.text
    assert model.calls == []
