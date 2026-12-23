import json
from types import SimpleNamespace as NS

import pytest

from denial_appeals.llm import batch


def ok(custom_id, text, stop="end_turn", tin=10, tout=5):
    message = NS(
        stop_reason=stop,
        content=[NS(type="text", text="ignored"), NS(type="text", text=text)],
        usage=NS(input_tokens=tin, output_tokens=tout),
    )
    return NS(custom_id=custom_id, result=NS(type="succeeded", message=message))


def other(custom_id, kind):
    return NS(custom_id=custom_id, result=NS(type=kind))


class FakeClient:
    def __init__(self, results, polls=0):
        self.created = []
        self.retrieved = 0
        self._results = results
        self._polls = polls
        self.messages = NS(batches=self)

    def create(self, requests):
        self.created.append(requests)
        return NS(id="batch_1")

    def retrieve(self, batch_id):
        assert batch_id == "batch_1"
        self.retrieved += 1
        status = "in_progress" if self.retrieved <= self._polls else "ended"
        return NS(processing_status=status)

    def results(self, batch_id):
        assert batch_id == "batch_1"
        return iter(self._results)


REQUESTS = {"a": {"p": 1}, "b": {"p": 2}, "c": {"p": 3}}


def test_run_returns_one_result_per_id_in_any_order(tmp_path):
    results = [ok("c", '{"x": 3}', tin=7, tout=2), ok("a", '{"x": 1}'), ok("b", '{"x": 2}')]
    sleeps = []
    client = FakeClient(results, polls=2)
    out = batch.run(client, REQUESTS, tmp_path / "s.json", sleep=sleeps.append)
    assert set(out) == {"a", "b", "c"}
    assert [out[k].data for k in "abc"] == [{"x": 1}, {"x": 2}, {"x": 3}]
    assert (out["c"].input_tokens, out["c"].output_tokens) == (7, 2)
    assert out["a"].error is None
    assert len(sleeps) == 2
    assert [r["custom_id"] for r in client.created[0]] == ["a", "b", "c"]


def test_run_gives_each_failure_its_reason(tmp_path):
    requests = {k: {} for k in ["r", "m", "s", "e", "x", "k", "j", "n", "gone"]}
    results = [
        ok("r", "", stop="refusal"),
        ok("m", "{}", stop="max_tokens"),
        ok("s", "{}", stop="schema_enforcement_failed"),
        other("e", "errored"),
        other("x", "expired"),
        other("k", "canceled"),
        ok("j", "not json"),
        ok("n", "[1]"),
        ok("unknown", "{}"),
    ]
    out = batch.run(FakeClient(results), requests, tmp_path / "s.json", sleep=lambda s: None)
    assert {k: v.error for k, v in out.items()} == {
        "r": "refusal",
        "m": "max_tokens",
        "s": "schema_enforcement_failed",
        "e": "errored",
        "x": "expired",
        "k": "canceled",
        "j": "bad_json",
        "n": "bad_json",
        "gone": "missing",
    }
    assert all(v.data is None for v in out.values())
    assert "unknown" not in out


def test_batch_id_is_saved_at_creation_and_resumed(tmp_path):
    state = tmp_path / "s.json"
    first = FakeClient([])

    def boom(batch_id):
        saved = json.loads(state.read_text())
        assert saved["batch_id"] == "batch_1"
        assert saved["hash"] == batch.requests_hash(REQUESTS)
        raise RuntimeError("api down")

    first.retrieve = boom
    with pytest.raises(RuntimeError):
        batch.run(first, REQUESTS, state, sleep=lambda s: None)
    assert len(first.created) == 1
    assert state.exists()

    second = FakeClient([ok(k, "{}") for k in REQUESTS])
    out = batch.run(second, REQUESTS, state, sleep=lambda s: None)
    assert second.created == []
    assert all(r.data == {} for r in out.values())


def test_state_of_other_requests_raises_before_creating(tmp_path):
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"batch_id": "old", "hash": "other"}))
    client = FakeClient([])
    with pytest.raises(batch.StateMismatch):
        batch.run(client, REQUESTS, state, sleep=lambda s: None)
    assert client.created == []
    assert json.loads(state.read_text())["batch_id"] == "old"


def test_polling_stops_at_its_limit_and_keeps_state(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "MAX_POLLS", 3)
    state = tmp_path / "s.json"
    client = FakeClient([], polls=99)
    with pytest.raises(batch.BatchNotEnded):
        batch.run(client, REQUESTS, state, sleep=lambda s: None)
    assert client.retrieved == 3
    assert state.exists()
