import logging
import os
import socket
import stat

import pytest
from fastapi.testclient import TestClient

from denial_appeals.web import settings
from denial_appeals.web.app import create_app

KEY = "sk-ant-" + "synthetic-" + "abcdefgh1234"
OTHER_KEY = "sk-ant-" + "attacker-" + "zzzzyyyy9999"
ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("the tests of this card use no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def local_client(home):
    return TestClient(create_app(home), base_url=ORIGIN, headers={"origin": ORIGIN})


def test_tests_run_with_no_network():
    with pytest.raises(AssertionError, match="no network"):
        socket.socket().connect(("127.0.0.1", 9))


def test_page_from_another_site_cannot_replace_the_key(tmp_path):
    http = local_client(tmp_path)
    http.post("/settings", data={"api_key": KEY})
    bare = TestClient(create_app(tmp_path), base_url=ORIGIN)
    for headers in ({"origin": "http://evil.example"}, {"origin": "null"}):
        resp = bare.post("/settings", data={"api_key": OTHER_KEY}, headers=headers)
        assert resp.status_code == 403, headers
    served = create_app(tmp_path, allowed_hosts=["127.0.0.1"])
    rebound = TestClient(served, base_url="http://rebound.example:8000")
    assert rebound.get("/settings").status_code == 403
    assert rebound.post("/settings", data={"api_key": OTHER_KEY}).status_code == 403
    assert settings.api_key(tmp_path) == KEY
    assert http.post("/settings", data={"api_key": OTHER_KEY}).status_code == 200
    assert settings.api_key(tmp_path) == OTHER_KEY


def test_key_is_stored_private_and_never_shown_in_full(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    http = local_client(tmp_path)
    assert settings.api_key(tmp_path) is None
    assert "No API key set" in http.get("/settings").text
    case = http.post(
        "/cases/new",
        data={
            "member_name": "Pat Example",
            "plan_name": "Plan",
            "claim_number": "C1",
            "service": "MRI",
            "age_range": "41 to 50",
        },
        follow_redirects=True,
    )
    posted = http.post("/settings", data={"api_key": KEY}, follow_redirects=False)
    assert posted.status_code == 303
    page = http.get("/settings")
    assert "1234" in page.text
    responses = [case, posted, page, http.get("/"), http.get("/cases/new")]
    for response in responses:
        assert KEY not in response.text
        assert KEY not in str(response.headers)
    assert KEY[:-4] not in page.text

    key_file = tmp_path / "settings" / "api_key"
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(key_file.parent).st_mode) == 0o700
    assert settings.api_key(tmp_path) == KEY
    assert list(key_file.parent.iterdir()) == [key_file]

    assert len(caplog.records) > 0
    assert all(KEY not in r.getMessage() for r in caplog.records)
    cases = tmp_path / "cases"
    files = [p for p in cases.rglob("*") if p.is_file()]
    assert len(files) == 1
    assert all(KEY.encode() not in p.read_bytes() for p in files)


def test_plain_client_saves_the_key(tmp_path):
    """A client with no origin header and the test host, as a script or a test drives it."""
    http = TestClient(create_app(tmp_path))
    page = http.post("/settings", data={"api_key": KEY})
    assert page.status_code == 200
    assert "1234" in page.text and KEY not in page.text
    assert settings.api_key(tmp_path) == KEY


def test_refused_key_changes_nothing(tmp_path):
    http = local_client(tmp_path)
    http.post("/settings", data={"api_key": KEY})
    for bad in ("", "   ", "a\nb", "a b"):
        resp = http.post("/settings", data={"api_key": bad})
        assert resp.status_code == 400
    assert settings.api_key(tmp_path) == KEY


QUEUE_TOKEN = "tok-" + "synthetic-" + "zzzz9999"
EHR_URL = "https://ehr.example.org/fhir"


def test_queue_settings_default_and_are_kept_in_a_file_only_the_user_reads(tmp_path):
    assert settings.queue_settings(tmp_path) == {
        "ehr_url": "",
        "ehr_token": "",
        "daily_limit_usd": 20,
    }
    values = {"ehr_url": EHR_URL + "/", "ehr_token": QUEUE_TOKEN, "daily_limit_usd": "35.5"}
    settings.set_queue_settings(tmp_path, values)
    assert settings.queue_settings(tmp_path) == {
        "ehr_url": EHR_URL,
        "ehr_token": QUEUE_TOKEN,
        "daily_limit_usd": 35.5,
    }
    path = tmp_path / "settings" / "queue.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "url",
    ["http://ehr.example.org/fhir", "https://u:p@ehr.example.org", "ftp://x", "https://h/?a=1"],
)
def test_set_queue_settings_refuses_an_address_the_ehr_check_refuses(tmp_path, url):
    from denial_appeals.ehr.fhir import check_base_url
    from denial_appeals.web.store import Refused

    with pytest.raises(ValueError):
        check_base_url(url)
    with pytest.raises(Refused) as error:
        settings.set_queue_settings(tmp_path, {"ehr_url": url})
    assert url not in str(error.value)
    assert not (tmp_path / "settings" / "queue.json").exists()


@pytest.mark.parametrize("limit", [-1, 10_001, "abc", "", None, True, float("nan"), float("inf")])
def test_set_queue_settings_refuses_a_limit_that_is_not_a_number_from_0_to_10000(tmp_path, limit):
    from denial_appeals.web.store import Refused

    with pytest.raises(Refused):
        settings.set_queue_settings(tmp_path, {"daily_limit_usd": limit})
    assert settings.queue_settings(tmp_path)["daily_limit_usd"] == 20


@pytest.mark.parametrize("limit", [0, 10_000, "7"])
def test_the_ends_of_the_limit_are_allowed(tmp_path, limit):
    settings.set_queue_settings(tmp_path, {"daily_limit_usd": limit})
    assert settings.queue_settings(tmp_path)["daily_limit_usd"] == float(limit)


def test_an_empty_token_keeps_the_one_stored(tmp_path):
    settings.set_queue_settings(tmp_path, {"ehr_token": QUEUE_TOKEN})
    settings.set_queue_settings(tmp_path, {"ehr_token": "", "daily_limit_usd": 5})
    assert settings.queue_settings(tmp_path)["ehr_token"] == QUEUE_TOKEN
    assert settings.queue_settings(tmp_path)["daily_limit_usd"] == 5


@pytest.mark.parametrize(
    "problem, words", [("key", "refused the API key"), ("credit", "has no credit left")]
)
def test_a_problem_of_the_key_is_shown_until_a_new_key_is_saved(
    tmp_path, monkeypatch, problem, words
):
    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(tmp_path))
    settings.set_api_key(tmp_path, "sk-test-0001")
    client = TestClient(create_app(), base_url=ORIGIN)
    for page in ("/", "/settings"):
        assert words not in client.get(page).text
    settings.set_key_problem(tmp_path, problem)
    for page in ("/", "/settings"):
        assert words in client.get(page).text
    saved = client.post("/settings", data={"api_key": "sk-test-0002"}, headers={"origin": ORIGIN})
    assert saved.status_code == 200
    for page in ("/", "/settings"):
        assert words not in client.get(page).text
