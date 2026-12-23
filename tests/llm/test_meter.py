import json
from types import SimpleNamespace as NS

import pytest

from denial_appeals.agent import judge
from denial_appeals.docs import read
from denial_appeals.draft import write
from denial_appeals.facts import extract
from denial_appeals.facts.schema import Facts
from denial_appeals.llm import meter
from denial_appeals.web import steps

M = 1_000_000


def test_cost_for_both_models_from_an_object_and_a_dict():
    sonnet = NS(input_tokens=M, output_tokens=M)
    assert meter.cost_usd("claude-sonnet-5-6", sonnet) == 12.0
    assert meter.cost_usd("claude-opus-5-6", sonnet) == 24.0
    assert meter.cost_usd("claude-sonnet-5-6", {"input_tokens": M, "output_tokens": 0}) == 2.0
    assert meter.cost_usd("claude-opus-5-6", {"input_tokens": 0, "output_tokens": M}) == 20.0
    assert meter.cost_usd("claude-opus-5-6", {"input_tokens": 500_000, "output_tokens": 0}) == 2.0


def test_cost_counts_cache_tokens_when_present():
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": M,
        "cache_read_input_tokens": 0,
    }
    assert meter.cost_usd("claude-sonnet-5-6", usage) == 2.5
    assert meter.cost_usd("claude-opus-5-6", usage) == 5.0
    read_only = NS(input_tokens=0, output_tokens=0, cache_read_input_tokens=M)
    assert meter.cost_usd("claude-sonnet-5-6", read_only) == 2.0
    assert meter.cost_usd("claude-opus-5-6", read_only) == 4.0
    both = {"input_tokens": M, "output_tokens": M, "cache_creation_input_tokens": M}
    assert meter.cost_usd("claude-sonnet-5-6", both) == 14.5


def test_unknown_model_raises_no_price_with_its_name():
    with pytest.raises(meter.NoPrice) as err:
        meter.cost_usd("claude-new-9", {"input_tokens": 1, "output_tokens": 1})
    assert "claude-new-9" in str(err.value)


class Inner:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.sent = []
        self.messages = NS(create=self.create)

    def create(self, **kwargs):
        self.sent.append(kwargs)
        if self.error:
            raise self.error
        return self.reply


def metered(inner, ok=True):
    records = []
    client = meter.Metered(inner, lambda *a: records.append(a), lambda: ok)
    return client, records


@pytest.mark.parametrize("stop", ["end_turn", "max_tokens", "refusal"])
def test_metered_passes_request_and_reply_and_records_once(stop):
    reply = NS(stop_reason=stop, content=[], usage=NS(input_tokens=M, output_tokens=M))
    inner = Inner(reply)
    client, records = metered(inner)
    request = {"model": "claude-sonnet-5-6", "max_tokens": 5, "messages": [{"role": "user"}]}
    got = client.messages.create(**request)
    assert got is reply
    assert inner.sent == [request]
    assert records == [("claude-sonnet-5-6", M, M, 12.0)]


def test_a_refused_call_does_not_reach_the_inner_client_or_record():
    inner = Inner(NS(usage=NS(input_tokens=1, output_tokens=1)))
    client, records = metered(inner, ok=False)
    with pytest.raises(meter.OverLimit):
        client.messages.create(model="claude-sonnet-5-6")
    assert inner.sent == []
    assert records == []


def test_a_model_without_price_is_refused_before_the_call():
    inner = Inner(NS(usage=NS(input_tokens=1, output_tokens=1)))
    client, records = metered(inner)
    with pytest.raises(meter.NoPrice):
        client.messages.create(model="claude-new-9")
    assert inner.sent == []
    assert records == []


def test_an_inner_error_passes_through_and_records_nothing():
    inner = Inner(error=OSError("down"))
    client, records = metered(inner)
    with pytest.raises(OSError):
        client.messages.create(model="claude-sonnet-5-6")
    assert len(inner.sent) == 1
    assert records == []


@pytest.mark.parametrize(
    "usage",
    [
        None,
        NS(),
        NS(input_tokens=5),
        NS(output_tokens=5),
        NS(input_tokens=None, output_tokens=5),
        {"input_tokens": 5, "output_tokens": None},
    ],
)
def test_a_reply_without_its_token_counts_is_an_error_not_a_free_call(usage):
    inner = Inner(NS(stop_reason="end_turn", usage=usage))
    client, records = metered(inner)
    with pytest.raises(meter.NoUsage):
        client.messages.create(model="claude-sonnet-5-6")
    assert len(inner.sent) == 1
    assert records == []


def test_a_dict_reply_without_usage_is_an_error():
    client, records = metered(Inner({"content": []}))
    with pytest.raises(meter.NoUsage):
        client.messages.create(model="claude-sonnet-5-6")
    assert records == []


def test_cost_usd_refuses_usage_without_token_counts():
    with pytest.raises(meter.NoUsage):
        meter.cost_usd("claude-sonnet-5-6", {})
    with pytest.raises(meter.NoUsage):
        meter.cost_usd("claude-sonnet-5-6", None)


class Script:
    """An inner client that answers each call with the next reply."""

    def __init__(self, texts):
        self.texts = list(texts)
        self.messages = NS(create=self.create)

    def create(self, **kwargs):
        text = self.texts.pop(0)
        return NS(
            stop_reason="end_turn",
            content=[NS(type="text", text=json.dumps(text))],
            usage=NS(input_tokens=10, output_tokens=5),
        )


def test_the_three_steps_through_a_metered_client_make_three_records():
    text = "The patient takes Drug A daily. The plan denied Drug B."
    script = Script(
        [
            {
                "requested_service": "Drug A",
                "diagnosis": None,
                "history": [],
                "prior_treatments": [],
                "plan_denial_reason": "The plan denied Drug B",
            },
            {"answer": "appeal", "probability": 0.8},
            {
                "claims": [{"text": "c", "document_id": "a.txt", "quote": "takes Drug A daily"}],
                "missing_documents": [],
                "recommended_documents": [],
            },
        ]
    )
    client, records = metered(script)
    extract.extract_one(client, "c1", "41-50", text)
    facts = Facts(case_id="c1", age_range="41-50", requested_service="Drug A")
    judge.judge_one(client, facts, 0.7)
    write.draft(client, {"a.txt": text})
    assert script.texts == []
    assert [r[0] for r in records] == [extract.MODEL, judge.MODEL, write.MODEL]
    assert [r[0] for r in records] == [
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-opus-5-6",
    ]
    assert all(r[1] == 10 and r[2] == 5 for r in records)


@pytest.mark.parametrize("error", [meter.OverLimit, meter.NoPrice, meter.NoUsage])
def test_limit_errors_are_not_step_errors(error):
    for module in (read, write, steps):
        assert not issubclass(error, module.STEP_ERRORS)
        assert not issubclass(error, module._step_errors())


@pytest.mark.parametrize("error", [meter.OverLimit, meter.NoPrice])
def test_a_step_does_not_report_a_limit_error_as_a_failed_document(error):
    class Stop:
        messages = NS(create=lambda **kw: (_ for _ in ()).throw(error("stop")))

    with pytest.raises(error):
        read.read_document(Stop(), "scan.pdf", b"%PDF-1.4")
    with pytest.raises(error):
        write.draft(Stop(), {"a.txt": "text"})
