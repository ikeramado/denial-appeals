import json
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from denial_appeals.data import download as dl

FIXTURE = Path(__file__).parent.parent / "fixtures" / "imr_synthetic.jsonl"


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """Record the waits between tries instead of sleeping."""
    recorded: list[float] = []
    monkeypatch.setattr(dl.time, "sleep", recorded.append)
    return recorded


def _records(n: int) -> list[dict]:
    return [{"_id": i + 1, "ReferenceID": f"SYN{i:04d}"} for i in range(n)]


class FakeApi:
    def __init__(self, records, total=None, page=None):
        self.records = records
        self.total = len(records) if total is None else total
        self.page = page or dl.PAGE_SIZE
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        q = parse_qs(urlparse(url).query)
        offset = int(q["offset"][0])
        limit = int(q["limit"][0])
        rows = self.records[offset : offset + min(limit, self.page)]
        return json.dumps({"result": {"total": self.total, "records": rows}}).encode()


def test_download_pages_until_total(tmp_path):
    records = _records(12_001)
    api = FakeApi(records)
    out = tmp_path / "raw" / "imr.jsonl"
    assert dl.download(out, api) == 12_001
    assert len(api.urls) == 3
    q = parse_qs(urlparse(api.urls[0]).query)
    assert urlparse(api.urls[0]).path.endswith("/datastore_search")
    assert q["resource_id"] == ["3340c5d7-4054-4d03-90e0-5f44290ed095"]
    assert json.loads(q["filters"][0]) == {
        "TreatmentCategory": "Pharmacy",
        "Type": "Medical Necessity",
    }
    assert q["sort"] == ["_id"]
    assert q["limit"] == ["5000"]
    assert [parse_qs(urlparse(u).query)["offset"] for u in api.urls] == [["0"], ["5000"], ["10000"]]
    lines = out.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == records


def test_download_writes_records_unchanged(tmp_path):
    records = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
    assert len(records) >= 40
    out = tmp_path / "imr.jsonl"
    assert dl.download(out, FakeApi(records, page=10)) == len(records)
    got = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert got == records


def test_download_retries_a_page_up_to_8_times(tmp_path):
    api = FakeApi(_records(3))
    calls = []

    def flaky(url):
        calls.append(url)
        if len(calls) < 8:
            raise urllib.error.HTTPError(url, 502, "bad gateway", None, None)
        return api(url)

    assert dl.download(tmp_path / "o.jsonl", flaky) == 3
    assert len(calls) == 8


def test_download_gives_up_after_8_tries_and_keeps_earlier_file(tmp_path):
    out = tmp_path / "o.jsonl"
    out.write_text("earlier\n")
    calls = []

    def down(url):
        calls.append(url)
        raise urllib.error.URLError("network down")

    with pytest.raises(RuntimeError):
        dl.download(out, down)
    assert len(calls) == 8
    assert out.read_text() == "earlier\n"
    assert [p.name for p in tmp_path.iterdir()] == ["o.jsonl"]


def test_download_fails_without_file_when_rows_do_not_add_up(tmp_path):
    out = tmp_path / "new" / "o.jsonl"
    with pytest.raises(RuntimeError):
        dl.download(out, FakeApi(_records(5), total=9))
    assert not out.exists()
    assert not list(out.parent.glob("*"))


def test_download_wrong_count_keeps_earlier_file(tmp_path):
    out = tmp_path / "o.jsonl"
    out.write_text("earlier\n")
    with pytest.raises(RuntimeError):
        dl.download(out, FakeApi(_records(5), total=9))
    assert out.read_text() == "earlier\n"


def test_download_failure_on_second_page_leaves_no_file(tmp_path):
    api = FakeApi(_records(6000))

    def second_fails(url):
        if parse_qs(urlparse(url).query)["offset"] == ["5000"]:
            raise OSError("reset")
        return api(url)

    out = tmp_path / "o.jsonl"
    with pytest.raises(RuntimeError):
        dl.download(out, second_fails)
    assert not out.exists()


def test_download_defaults_to_data_raw(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert dl.DEFAULT_OUT == Path("data/raw/imr.jsonl")
    assert dl.main([], fetch=FakeApi(_records(2))) == 0
    assert (tmp_path / "data" / "raw" / "imr.jsonl").exists()


def test_download_retries_a_cut_short_or_resultless_body(tmp_path):
    api = FakeApi(_records(3))
    bodies = [b'{"result": {"tot', b'{"success": false}', b"<html>502</html>"]
    calls = []

    def flaky(url):
        calls.append(url)
        if len(calls) <= len(bodies):
            return bodies[len(calls) - 1]
        return api(url)

    assert dl.download(tmp_path / "o.jsonl", flaky) == 3
    assert len(calls) == 4


def test_tries_of_a_page_are_spaced_by_retry_wait(tmp_path, waits):
    calls = []

    def html_error_page(url):
        calls.append(url)
        return b"<html>502 Bad Gateway</html>"

    with pytest.raises(RuntimeError):
        dl.download(tmp_path / "o.jsonl", html_error_page)
    assert len(calls) == 8
    assert waits == [1.0, 2.0, 4.0, 8.0, 16.0, 16.0, 16.0]
    assert waits[0] == dl.RETRY_WAIT
    assert max(waits) == dl.MAX_WAIT


def test_the_default_fetch_names_a_plain_client(monkeypatch):
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"body"

    def urlopen(request, timeout):
        seen.append((request, timeout))
        return Response()

    monkeypatch.setattr(dl.urllib.request, "urlopen", urlopen)
    assert dl.default_fetch(dl._url(0)) == b"body"
    assert len(seen) == 1
    request, timeout = seen[0]
    assert request.full_url == dl._url(0)
    agent = request.get_header("User-agent")
    assert agent and not agent.startswith("Python-urllib")
    assert timeout == dl.TIMEOUT


def test_a_first_try_that_works_waits_for_nothing(tmp_path, waits):
    dl.download(tmp_path / "o.jsonl", FakeApi(_records(3)))
    assert waits == []


def test_download_refuses_a_total_that_changes_between_pages(tmp_path):
    records = _records(6000)
    api = FakeApi(records)

    def shrinking(url):
        body = json.loads(api(url))
        if parse_qs(urlparse(url).query)["offset"] == ["5000"]:
            body["result"]["total"] = 5999
            body["result"]["records"] = records[5001:]
        return json.dumps(body).encode()

    out = tmp_path / "o.jsonl"
    with pytest.raises(RuntimeError, match="total changed"):
        dl.download(out, shrinking)
    assert not out.exists()


def test_download_stops_at_max_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "MAX_PAGES", 3)
    records = _records(50)
    api = FakeApi(records, page=10)
    out = tmp_path / "o.jsonl"
    with pytest.raises(RuntimeError, match="pages"):
        dl.download(out, api)
    assert len(api.urls) == 3
    assert not out.exists()


def test_download_reads_exactly_max_pages_when_they_suffice(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "MAX_PAGES", 5)
    api = FakeApi(_records(50), page=10)
    assert dl.download(tmp_path / "o.jsonl", api) == 50
    assert len(api.urls) == 5


def test_main_reports_a_failed_download_without_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def down(url):
        raise urllib.error.URLError("network down")

    assert dl.main([], fetch=down) == 1
    assert "download failed" in capsys.readouterr().err
    assert not (tmp_path / "data" / "raw" / "imr.jsonl").exists()
