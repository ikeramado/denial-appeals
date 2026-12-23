import dataclasses
import json

import pytest

from denial_appeals.facts import schema

CUT = "The patient has  Crohn disease.\nShe took drug A for 12 weeks.  The plan denied it."


def _facts(**kw):
    base = {
        "case_id": "c1",
        "age_range": "40-49",
        "requested_service": "x",
        "diagnosis": None,
        "history": ("a",),
        "prior_treatments": (),
        "plan_denial_reason": None,
    }
    base.update(kw)
    return schema.Facts(**base)


def test_roundtrip():
    f = _facts(diagnosis="d", prior_treatments=("p", "q"))
    assert schema.Facts.from_dict(f.to_dict()) == f
    assert f.to_dict()["history"] == ["a"]


def test_from_dict_unknown_key():
    d = _facts().to_dict()
    d["extra"] = 1
    with pytest.raises(ValueError):
        schema.Facts.from_dict(d)


def test_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _facts().case_id = "z"


def test_verbatim_kept_with_whitespace_collapsed():
    facts, dropped = schema.check_facts(
        "c1",
        "40-49",
        {"diagnosis": "Crohn   disease", "history": ["took drug A for 12 weeks"]},
        CUT,
    )
    assert facts.diagnosis == "Crohn disease"
    assert facts.history == ("took drug A for 12 weeks",)
    assert dropped == []


def test_span_is_a_plain_substring_even_inside_a_word():
    facts, dropped = schema.check_facts("c1", "40-49", {"diagnosis": "rohn dise"}, CUT)
    assert facts.diagnosis == "rohn dise"
    assert dropped == []


def test_paraphrase_number_empty_and_case_dropped():
    facts, dropped = schema.check_facts(
        "c1",
        "40-49",
        {
            "diagnosis": "Crohn's disease",
            "history": ["took drug A for 13 weeks", "   ", "she took DRUG A"],
            "prior_treatments": [""],
        },
        CUT,
    )
    assert facts.diagnosis is None
    assert facts.history == ()
    assert facts.prior_treatments == ()
    got = {(d.field, d.span, d.reason) for d in dropped}
    assert got == {
        ("diagnosis", "Crohn's disease", "not_verbatim"),
        ("history", "took drug A for 13 weeks", "not_verbatim"),
        ("history", "   ", "empty"),
        ("history", "she took DRUG A", "not_verbatim"),
        ("prior_treatments", "", "empty"),
    }


def test_facts_from_lists_and_json_roundtrip():
    f = schema.Facts(case_id="c1", age_range="40-49", history=["a", "b"], prior_treatments=["p"])
    assert f.history == ("a", "b")
    back = schema.Facts.from_dict(json.loads(json.dumps(f.to_dict())))
    assert back == f


def test_from_dict_optional_fields_default():
    f = schema.Facts.from_dict({"case_id": "c1", "age_range": "40-49"})
    assert f.requested_service is None
    assert f.history == ()


def test_from_dict_unknown_key_raises_value_error():
    with pytest.raises(ValueError):
        schema.Facts.from_dict({"case_id": "c", "age_range": "a", "bogus": 1})


def test_malformed_list_field_is_recorded_as_dropped():
    facts, dropped = schema.check_facts("c", "40-49", {"history": {"a": 1}}, CUT)
    assert facts.history == ()
    assert [(d.field, d.reason) for d in dropped] == [("history", "not_verbatim")]
