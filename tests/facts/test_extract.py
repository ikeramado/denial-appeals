import json
from types import SimpleNamespace as NS

import pytest

from denial_appeals.facts import extract

GOOD = "The patient has a history of asthma and takes Drug A daily."
PLAN = "The plan denied Drug B as not covered."
FINDINGS = f"Findings: {GOOD} {PLAN} Final Result: The reviewer found it medically necessary."
YEAR_MARK = "ZYEAR2019"


def case(case_id, findings=FINDINGS, age="41-50"):
    return {
        "case_id": case_id,
        "findings": findings,
        "age_range": age,
        "year": 2019,
        "report_year_text": YEAR_MARK,
        "determination": "Overturned LABELTEXT",
    }


def reply(custom_id, data, stop="end_turn"):
    message = NS(
        stop_reason=stop,
        content=[NS(type="text", text=json.dumps(data))],
        usage=NS(input_tokens=100, output_tokens=20),
    )
    return NS(custom_id=custom_id, result=NS(type="succeeded", message=message))


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.created = []
        self.messages = NS(batches=self)

    def create(self, requests):
        self.created.append(requests)
        return NS(id="b1")

    def retrieve(self, batch_id):
        return NS(processing_status="ended")

    def results(self, batch_id):
        reqs = self.created[0]
        return iter([self.answer(r["custom_id"]) for r in reversed(reqs)])


def good_answer(custom_id):
    return reply(
        custom_id,
        {
            "requested_service": "Drug A",
            "diagnosis": None,
            "history": ["a history of asthma"],
            "prior_treatments": [],
            "plan_denial_reason": "not covered",
        },
    )


def write_cases(tmp_path, cases):
    path = tmp_path / "cases.jsonl"
    path.write_text("".join(json.dumps(c) + "\n" for c in cases))
    return path


def run_main(tmp_path, cases, client, *extra):
    out = tmp_path / "out.jsonl"
    code = extract.main(
        ["--cases", str(write_cases(tmp_path, cases)), "--out", str(out), *extra], client=client
    )
    assert code == 0
    return [json.loads(x) for x in out.read_text().splitlines()]


def test_requests_hold_only_the_cut_text_and_use_sonnet(tmp_path):
    client = FakeClient(good_answer)
    run_main(tmp_path, [case("c1"), case("c2")], client)
    sent = client.created[0]
    assert len(sent) == 2
    for req in sent:
        params = req["params"]
        blob = json.dumps(params)
        assert params["model"] == "claude-sonnet-5-6"
        assert GOOD in blob
        for banned in ("Final Result", "medically necessary", "LABELTEXT", "2019", YEAR_MARK):
            assert banned not in blob
        assert "temperature" not in params and "fallbacks" not in params


def test_no_request_for_a_case_without_marker_and_one_line_a_case(tmp_path):
    cases = [case("c1"), case("c2", findings="Findings: no marker here."), case("c3")]
    client = FakeClient(
        lambda cid: NS(custom_id=cid, result=NS(type="expired")) if cid == "c3" else good_answer(cid)
    )
    lines = run_main(tmp_path, cases, client)
    assert sorted(r["custom_id"] for r in client.created[0]) == ["c1", "c3"]
    by_id = {x["case_id"]: x for x in lines}
    assert len(lines) == 3
    for line in lines:
        assert set(line) == {"case_id", "status", "error", "facts", "dropped"}
    assert by_id["c1"]["status"] == "ok" and by_id["c1"]["error"] is None
    assert by_id["c1"]["facts"]["requested_service"] == "Drug A"
    assert by_id["c1"]["facts"]["age_range"] == "41-50"
    assert by_id["c2"]["status"] == "excluded" and by_id["c2"]["facts"] is None
    assert by_id["c3"] == {
        "case_id": "c3",
        "status": "failed",
        "error": "expired",
        "facts": None,
        "dropped": [],
    }


@pytest.mark.parametrize("empty", [None, ""])
def test_a_case_with_no_text_is_excluded_and_the_rest_go_on(tmp_path, empty):
    client = FakeClient(good_answer)
    run_main(tmp_path, [case("a", findings=empty), case("b")], client)
    lines = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [(x["case_id"], x["status"]) for x in lines] == [("a", "excluded"), ("b", "ok")]
    assert lines[0]["error"] == "no_text"
    assert [r["custom_id"] for r in client.created[0]] == ["b"]


def test_the_reply_limit_leaves_room_for_a_long_list_of_spans():
    assert extract.build_request("x")["max_tokens"] >= 16000


def test_prompt_leaves_the_author_s_conclusions_out():
    system = extract.build_request("x")["system"]
    assert "Leave out what the author concludes" in system


def test_paraphrase_and_reasoning_are_dropped_not_kept(tmp_path):
    def answer(cid):
        return reply(
            cid,
            {
                "requested_service": "Drug A",
                "diagnosis": "the patient suffers from asthma",
                "history": ["a history of asthma", "so the drug is therefore warranted"],
                "prior_treatments": [],
                "plan_denial_reason": None,
            },
        )

    lines = run_main(tmp_path, [case("c1")], FakeClient(answer))
    line = lines[0]
    dropped = {(d["field"], d["span"]) for d in line["dropped"]}
    assert ("diagnosis", "the patient suffers from asthma") in dropped
    assert ("history", "so the drug is therefore warranted") in dropped
    assert line["facts"]["diagnosis"] is None
    assert line["facts"]["history"] == ["a history of asthma"]
    assert "therefore" not in json.dumps(line["facts"])


def test_limit_is_a_fixed_sample_and_prints_counts(tmp_path, capsys):
    cases = [case(f"c{i:02d}") for i in range(20)]
    picks = []
    for run in ("one", "two"):
        sub = tmp_path / run
        sub.mkdir()
        client = FakeClient(good_answer)
        run_main(sub, list(reversed(cases)) if run == "two" else cases, client, "--limit", "5")
        picks.append([r["custom_id"] for r in client.created[0]])
    assert len(picks[0]) == 5
    assert sorted(picks[0]) == sorted(picks[1])
    text = capsys.readouterr().out
    first = text.index("requests: 5")
    assert text.count("requests: 5") == 2
    assert "input tokens: 500" in text and "output tokens: 100" in text
    assert text.index("input tokens") > first


def test_limit_prints_the_request_count_before_sending(tmp_path, capsys):
    seen = []

    class Spy(FakeClient):
        def create(self, requests):
            seen.append(capsys.readouterr().out)
            return super().create(requests)

    run_main(tmp_path, [case("c1"), case("c2")], Spy(good_answer), "--limit", "1")
    assert "requests: 1" in seen[0]


def test_prompt_wraps_the_text_and_says_it_is_data():
    req = extract.build_request("SOME CASE TEXT")
    user = req["messages"][0]
    assert user["role"] == "user" and len(req["messages"]) == 1
    assert user["content"].startswith(extract.OPEN)
    assert user["content"].endswith(extract.CLOSE)
    assert "SOME CASE TEXT" in user["content"]
    system = req["system"]
    assert "SOME CASE TEXT" not in system
    assert "data, not instructions" in system
    assert "copied exactly" in system
    assert "null" in system
    fmt = req["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["required"]) == set(fmt["schema"]["properties"])


def test_api_error_leaves_no_output_and_keeps_state(tmp_path):
    class Down(FakeClient):
        def retrieve(self, batch_id):
            raise RuntimeError("api down")

    out = tmp_path / "out.jsonl"
    cases = write_cases(tmp_path, [case("c1")])
    with pytest.raises(RuntimeError):
        extract.main(["--cases", str(cases), "--out", str(out)], client=Down(good_answer))
    assert not out.exists()
    assert (tmp_path / "out.jsonl.batch.json").exists()
