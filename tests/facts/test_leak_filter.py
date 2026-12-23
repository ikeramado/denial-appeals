import pytest

from denial_appeals.facts import leaks, schema

REQUIRED = [
    "medically necessary",
    "medical necessity",
    "medically indicated",
    "medically appropriate",
    "necessary",
    "necessity",
    "indicated",
    "appropriate",
    "inappropriate",
    "warranted",
    "justified",
    "reasonable",
    "therefore",
    "thus",
    "reviewer",
    "determined",
    "overturn",
    "uphold",
    "upheld",
    "standard of care",
    "supports",
    "supported",
    "recommend",
    "should",
    "meets",
    "insufficient evidence",
    "investigational",
    "experimental",
    "support the",
    "support use",
    "support this",
    "not support",
    "not meet",
    "meet the criteria",
    "meet the requirements",
    "meet criteria",
    "meet these",
    "meet this",
    "efficacy",
    "superior to",
    "literature",
    "guideline",
    "not met",
    "met the criteria",
    "met the requirements",
    "in summary",
    "in conclusion",
    "shown to",
    "researchers",
    "research has",
    "research shows",
    "research demonstrates",
    "research suggests",
    "clinical trials found",
    "clinical trials show",
    "clinical trials demonstrate",
    "lack of documentation",
]


def test_hyphenated_term_is_found():
    assert "medically necessary" in leaks.find_leaks("it is Medically-Necessary")


def test_lexicon_holds_required_terms():
    assert set(REQUIRED) <= set(leaks.LEXICON)


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("Medical Necessity", "medical necessity"),
        ("MEDICALLY INDICATED", "medically indicated"),
        ("was Overturned", "overturn"),
        ("UPHELD", "upheld"),
    ],
)
def test_find_leaks_hits(text, term):
    assert term in leaks.find_leaks(text)


@pytest.mark.parametrize(
    "text",
    [
        "the patient does not meet the requirements for the drug",
        "the patient has not met the criteria",
        "the guidelines favor the use of the drug",
        "the records do not support the request",
        "Drug A is superior to Drug B",
        "several clinical trials found a response",
        "the patient met the criteria for the drug",
        "the drug has been shown to be beneficial",
    ],
)
def test_a_judgment_in_other_words_is_dropped(text):
    facts, dropped = schema.check_facts("c", "30-39", {"history": [text]}, text)
    assert facts.history == ()
    assert [d.reason for d in dropped] == ["leak"]


@pytest.mark.parametrize(
    "text",
    [
        "tried metformin and methotrexate",
        "metastatic disease since 2019",
        "lack of response to Drug A",
        "superior vena cava syndrome",
        "ventilator support at night",
        "supportive care and nutritional support",
        "enrolled in a clinical trial of Drug A",
        "took part in a research study in 2020",
        "attends a weekly support group meeting",
        "ventilator support therapy at night",
        "nutritional support therapy",
        "unable to meet them at the clinic",
        "she met them in March 2021",
        "met the oncologist in March 2021",
        "unable to meet the dietitian",
        "enrolled in two clinical trials of Drug A",
    ],
)
def test_a_plain_fact_near_the_terms_is_kept(text):
    facts, dropped = schema.check_facts("c", "30-39", {"history": [text]}, text)
    assert facts.history == (text,)
    assert dropped == []


def test_mid_word_cut_leak_is_dropped():
    leak = "Therefore, the requested drug is medically necessary."
    trimmed = leak[1:-2]
    assert leaks.find_leaks(trimmed) == []
    facts, dropped = schema.check_facts("c", "30-39", {"history": [trimmed]}, "a. " + leak)
    assert facts.history == ()
    assert [d.reason for d in dropped] == ["leak"]


def test_find_leaks_names_terms():
    assert "medical necessity" in leaks.find_leaks("a medical necessity b")
    assert "overturn" in leaks.find_leaks("it was overturned")
    assert "upheld" in leaks.find_leaks("it was upheld")


def test_find_leaks_names_the_card_words_themselves():
    for word in ("medical necessity", "medically indicated", "overturned", "upheld"):
        assert word in leaks.find_leaks("The " + word.upper() + " note.")


def test_find_leaks_clean_and_word_start_only():
    assert leaks.find_leaks("failed methotrexate and mesalamine") == []
    assert leaks.find_leaks("body mass index (BMI) of 37.03") == []
    assert leaks.find_leaks("unnecessary") == []


@pytest.mark.parametrize("term", leaks.LEXICON)
def test_every_term_drops_verbatim_span(term):
    span = "the note says " + term + " here"
    facts, dropped = schema.check_facts("c", "30-39", {"history": [span]}, "x. " + span + ". y")
    assert facts.history == ()
    assert [(d.field, d.reason) for d in dropped] == [("history", "leak")]


def test_clean_spans_kept():
    cut_text = "She failed methotrexate and mesalamine. Her body mass index (BMI) of 37.03."
    facts, dropped = schema.check_facts(
        "c",
        "30-39",
        {
            "prior_treatments": ["failed methotrexate and mesalamine"],
            "history": ["body mass index (BMI) of 37.03"],
        },
        cut_text,
    )
    assert facts.prior_treatments == ("failed methotrexate and mesalamine",)
    assert facts.history == ("body mass index (BMI) of 37.03",)
    assert dropped == []


def test_planted_leak_in_no_field():
    leak = "Therefore, the requested drug is medically necessary."
    cut_text = "The patient has asthma. " + leak + " Other note."
    proposed = {
        "requested_service": leak,
        "diagnosis": leak,
        "plan_denial_reason": leak,
        "history": [leak],
        "prior_treatments": [leak],
    }
    facts, dropped = schema.check_facts("c", "30-39", proposed, cut_text)
    shown = str(facts.to_dict())
    assert "necessary" not in shown
    assert "Therefore" not in shown
    assert len(dropped) == 5
    assert {d.reason for d in dropped} == {"leak"}
