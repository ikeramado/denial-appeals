import json
from types import SimpleNamespace as NS

import pytest

from denial_appeals.agent import judge
from denial_appeals.facts.schema import Facts

FACTS = Facts(case_id="c1", age_range="41-50", requested_service="Drug A", history=("asthma",))


def message(data=None, stop="end_turn", raw=None, blocks=None):
    if blocks is None:
        blocks = [NS(type="text", text=raw if raw is not None else json.dumps(data))]
    return NS(stop_reason=stop, content=blocks, usage=NS(input_tokens=1, output_tokens=1))


class Client:
    def __init__(self, reply):
        self.reply = reply
        self.sent = []
        self.messages = NS(create=self.create)

    def create(self, **kwargs):
        self.sent.append(kwargs)
        return self.reply


def test_judge_one_sends_build_request_and_returns_answer():
    client = Client(message({"answer": "appeal", "probability": 0.8}))
    got = judge.judge_one(client, FACTS, 0.7)
    assert client.sent == [judge.build_request(FACTS, 0.7)]
    assert got == judge.Answer("appeal", 0.8)


@pytest.mark.parametrize(
    "reply, reason",
    [
        (message(stop="max_tokens", data={}), "max_tokens"),
        (message(blocks=[]), "bad_json"),
        (message(raw="nope"), "bad_json"),
        (message(raw="3"), "bad_json"),
    ],
)
def test_judge_one_bad_reply_raises_with_reason(reply, reason):
    with pytest.raises(judge.JudgeFailed) as err:
        judge.judge_one(Client(reply), FACTS, 0.7)
    assert err.value.reason == reason


@pytest.mark.parametrize(
    "data",
    [
        {"answer": "maybe", "probability": 0.5},
        {"answer": "appeal", "probability": 1.5},
        {"answer": "do_not_appeal", "probability": -0.1},
        {"answer": "appeal", "probability": 0.2},
    ],
)
def test_judge_one_refuses_invalid_answer(data):
    with pytest.raises(judge.InvalidAnswer):
        judge.judge_one(Client(message(data)), FACTS, 0.7)


def test_judge_one_reads_a_reply_given_as_plain_dicts():
    reply = {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": json.dumps({"answer": "appeal", "probability": 0.8})}],
    }
    assert judge.judge_one(Client(reply), FACTS, 0.7) == judge.Answer("appeal", 0.8)
    cut = {"stop_reason": "max_tokens", "content": []}
    with pytest.raises(judge.JudgeFailed) as err:
        judge.judge_one(Client(cut), FACTS, 0.7)
    assert err.value.reason == "max_tokens"


def test_prior_rate_and_source():
    assert judge.PRIOR_RATE == 845 / 1131
    assert judge.PRIOR_SOURCE == (
        "Pharmacy / Medical Necessity, California IMR, 2024: 845 of 1,131 denials overturned"
    )
