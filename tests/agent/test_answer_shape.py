import pytest

from denial_appeals.agent import judge
from denial_appeals.agent.judge import InvalidAnswer


@pytest.mark.parametrize(
    "word, p",
    [
        ("appeal", 0.5),
        ("appeal", 1),
        ("appeal", 0.73),
        ("do_not_appeal", 0),
        ("do_not_appeal", 0.49),
        ("not_enough_information", 0),
        ("not_enough_information", 0.5),
        ("not_enough_information", 1),
    ],
)
def test_accepts_a_word_with_its_probability(word, p):
    got = judge.check_answer({"answer": word, "probability": p})
    assert got.answer == word
    assert got.probability == p


@pytest.mark.parametrize(
    "data",
    [
        {"answer": "maybe", "probability": 0.7},
        {"answer": "do not appeal", "probability": 0.2},
        {"answer": None, "probability": 0.7},
        {"answer": "appeal", "probability": 1.01},
        {"answer": "appeal", "probability": -0.1},
        {"answer": "not_enough_information", "probability": 1.5},
        {"answer": "not_enough_information", "probability": -0.5},
        {"answer": "appeal", "probability": float("nan")},
        {"answer": "not_enough_information", "probability": float("nan")},
        {"answer": "appeal", "probability": True},
        {"answer": "do_not_appeal", "probability": False},
        {"answer": "not_enough_information", "probability": True},
        {"answer": "appeal", "probability": "0.7"},
        {"answer": "appeal"},
        {"probability": 0.7},
        {},
        {"answer": "appeal", "probability": 10**400},
        {"answer": "appeal", "probability": float("inf")},
        {"answer": "appeal", "probability": 0.49},
        {"answer": "do_not_appeal", "probability": 0.5},
        {"answer": "do_not_appeal", "probability": 0.9},
    ],
)
def test_refuses_any_other_answer(data):
    with pytest.raises(InvalidAnswer):
        judge.check_answer(data)
