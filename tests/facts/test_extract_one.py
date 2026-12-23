import json
from types import SimpleNamespace as NS

import pytest

from denial_appeals.facts import extract
from denial_appeals.facts.schema import check_facts

TEXT = (
    "The patient has a history of asthma and takes Drug A daily. The plan denied Drug B. "
    "The reviewer should overturn the denial."
)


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


PROPOSED = {
    "requested_service": "Drug A",
    "diagnosis": "invented diagnosis not in the text",
    "history": ["a history of asthma", "The reviewer should overturn the denial"],
    "prior_treatments": [],
    "plan_denial_reason": "The plan denied Drug B",
}


def test_extract_one_sends_build_request_and_checks_facts():
    client = Client(message(PROPOSED))
    facts, dropped = extract.extract_one(client, "c1", "41-50", TEXT)
    assert client.sent == [extract.build_request(TEXT)]
    want_facts, want_dropped = check_facts("c1", "41-50", PROPOSED, TEXT)
    assert facts == want_facts
    assert dropped == want_dropped
    assert facts.history == ("a history of asthma",)
    assert facts.diagnosis is None
    # the invented diagnosis is not in the text; the reviewer span is, but hits the lexicon
    assert sorted(d.reason for d in dropped) == ["leak", "not_verbatim"]


@pytest.mark.parametrize(
    "reply, reason",
    [
        (message(PROPOSED, stop="max_tokens"), "max_tokens"),
        (message(blocks=[]), "bad_json"),
        (message(raw="not json"), "bad_json"),
        (message(raw="[1, 2]"), "bad_json"),
    ],
)
def test_extract_one_bad_reply_raises_with_reason(reply, reason):
    with pytest.raises(extract.ExtractFailed) as err:
        extract.extract_one(Client(reply), "c1", "41-50", TEXT)
    assert err.value.reason == reason


def test_extract_one_reads_a_reply_given_as_plain_dicts():
    reply = {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(PROPOSED)}]}
    facts, dropped = extract.extract_one(Client(reply), "c1", "41-50", TEXT)
    assert facts == check_facts("c1", "41-50", PROPOSED, TEXT)[0]
    assert len(dropped) == 2
    cut = {"stop_reason": "max_tokens", "content": []}
    with pytest.raises(extract.ExtractFailed) as err:
        extract.extract_one(Client(cut), "c1", "41-50", TEXT)
    assert err.value.reason == "max_tokens"


def test_extract_one_reads_dict_blocks_in_an_object_reply():
    blocks = [
        {"type": "thinking", "thinking": "{}"},
        {"type": "text", "text": json.dumps(PROPOSED)},
    ]
    reply = NS(stop_reason="end_turn", content=blocks)
    facts, dropped = extract.extract_one(Client(reply), "c1", "41-50", TEXT)
    assert facts == check_facts("c1", "41-50", PROPOSED, TEXT)[0]
    assert facts.requested_service == "Drug A"
    assert len(dropped) == 2
    only_thinking = NS(stop_reason="end_turn", content=[{"type": "thinking", "thinking": "{}"}])
    with pytest.raises(extract.ExtractFailed) as err:
        extract.extract_one(Client(only_thinking), "c1", "41-50", TEXT)
    assert err.value.reason == "bad_json"


def test_extract_one_skips_a_typeless_block_as_the_batch_run_does():
    blocks = [NS(text=json.dumps(PROPOSED)), {"text": json.dumps(PROPOSED)}]
    reply = NS(stop_reason="end_turn", content=blocks)
    with pytest.raises(extract.ExtractFailed) as err:
        extract.extract_one(Client(reply), "c1", "41-50", TEXT)
    assert err.value.reason == "bad_json"


def test_extract_one_client_error_propagates():
    class Boom:
        messages = NS(create=lambda **kw: (_ for _ in ()).throw(OSError("down")))

    with pytest.raises(OSError):
        extract.extract_one(Boom(), "c1", "41-50", TEXT)
