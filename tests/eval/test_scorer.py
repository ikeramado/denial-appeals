import random

import pytest

from denial_appeals.eval import scorer

HISTORY = [
    {"year": 2022, "total": 20, "overturned": 4},
    {"year": 2024, "total": 10, "overturned": 8},
]
# last_year 0.8, all_years 12/30 = 0.4


def ans(case_id, status, answer=None, probability=None):
    return {"case_id": case_id, "status": status, "answer": answer, "probability": probability}


def lab(case_id, overturned, year=2025, conflict=False):
    return {"case_id": case_id, "year": year, "overturned": overturned, "label_conflict": conflict}


ANSWERS = [
    ans("c1", "answered", "appeal", 0.9),
    ans("c2", "answered", "do_not_appeal", 0.2),
    ans("c3", "answered", "appeal", 0.6),
    ans("c4", "answered", "not_enough_information", 0.1),
    ans("c5", "failed"),
    ans("c6", "excluded"),
]
LABELS = [
    lab("c1", True),
    lab("c2", False),
    lab("c3", False, conflict=True),
    lab("c4", True),
    lab("c5", False),
    lab("c6", True, conflict=True),
]


def test_scores_match_hand_worked_numbers():
    s = scorer.score(ANSWERS, LABELS, HISTORY)
    # agent probabilities: .9 .2 .6 .8 .8 against 1 0 0 1 0
    assert s["n"] == 5
    assert s["agent_brier"] == pytest.approx((0.01 + 0.04 + 0.36 + 0.04 + 0.64) / 5)
    assert s["agent_accuracy"] == pytest.approx(3 / 5)
    assert s["last_year_rate"] == pytest.approx(0.8)
    assert s["last_year_brier"] == pytest.approx((0.04 + 0.64 + 0.64 + 0.04 + 0.64) / 5)
    assert s["last_year_accuracy"] == pytest.approx(2 / 5)
    assert s["all_years_rate"] == pytest.approx(0.4)
    assert s["all_years_brier"] == pytest.approx((0.36 + 0.16 + 0.16 + 0.36 + 0.16) / 5)
    assert s["all_years_accuracy"] == pytest.approx(3 / 5)
    assert s["diff_mean"] == pytest.approx(0.218 - 0.4)


def test_half_probability_predicts_overturned():
    s = scorer.score([ans("a", "answered", "appeal", 0.5)], [lab("a", True)], HISTORY)
    assert s["agent_accuracy"] == 1.0


def test_abstained_failed_excluded_coverage_and_counts():
    s = scorer.score(ANSWERS, LABELS, HISTORY)
    assert s["excluded"] == 1
    assert s["failed"] == 1
    assert s["abstained"] == 1
    assert s["label_conflicts"] == 1  # the excluded case's conflict is not counted
    assert s["coverage"] == pytest.approx(3 / 5)
    # the abstained probability 0.1 is ignored: the case is scored at 0.8
    only = scorer.score([ANSWERS[3]], [LABELS[3]], HISTORY)
    assert only["agent_brier"] == pytest.approx(0.04)
    assert only["coverage"] == 0


def test_excluded_case_leaves_agent_and_baselines_alike():
    without = scorer.score(ANSWERS[:5], LABELS[:5], HISTORY)
    with_it = scorer.score(ANSWERS, LABELS, HISTORY)
    for key in ("agent_brier", "last_year_brier", "all_years_brier", "diff_mean"):
        assert with_it[key] == without[key]


@pytest.mark.parametrize(
    "answers,labels,history",
    [
        (ANSWERS[:5], LABELS, HISTORY),
        (ANSWERS, LABELS[:5], HISTORY),
        (ANSWERS + [ANSWERS[0]], LABELS, HISTORY),
        (ANSWERS, LABELS + [LABELS[0]], HISTORY),
        (ANSWERS, LABELS[:5] + [lab("c6", True, year=2024)], HISTORY),
        (ANSWERS, [lab("c1", "false")] + LABELS[1:], HISTORY),
        (ANSWERS, [lab("c1", True, year="2024")] + LABELS[1:], HISTORY),
        (ANSWERS, LABELS, [{"year": "2024", "total": 10, "overturned": 8}]),
    ],
    ids=[
        "no label",
        "no answer",
        "repeat answer",
        "repeat label",
        "year in history",
        "overturned a string",
        "year a string",
        "history year a string",
    ],
)
def test_refusals(answers, labels, history):
    with pytest.raises(scorer.Refused):
        scorer.score(answers, labels, history)


def test_interval_is_percentiles_of_paired_bootstrap_with_fixed_seed():
    n = 40
    probs = [(i + 1) / 41 for i in range(n)]
    outcomes = [i % 3 == 0 for i in range(n)]
    answers = [ans(f"c{i}", "answered", "appeal", probs[i]) for i in range(n)]
    labels = [lab(f"c{i}", outcomes[i]) for i in range(n)]
    s = scorer.score(answers, labels, HISTORY)
    diffs = [(probs[i] - outcomes[i]) ** 2 - (0.8 - outcomes[i]) ** 2 for i in range(n)]
    assert len(set(diffs)) > 10
    rng = random.Random(scorer.SEED)
    means = sorted(sum(rng.choice(diffs) for _ in diffs) / n for _ in range(10_000))
    assert scorer.RESAMPLES == 10_000
    # 0.025 and 0.975 of 9999 gaps: positions 249.975 and 9749.025
    low = means[249] + (means[250] - means[249]) * 0.975
    high = means[9749] + (means[9750] - means[9749]) * 0.025
    assert s["diff_low"] == pytest.approx(low, abs=1e-9)
    assert s["diff_high"] == pytest.approx(high, abs=1e-9)
    assert s["diff_low"] < s["diff_mean"] < s["diff_high"]
    assert scorer.score(answers, labels, HISTORY) == s


def test_percentile_by_hand():
    assert scorer.percentile([5, 1, 3, 2, 4], 50) == 3
    assert scorer.percentile([1, 2, 3, 4, 5], 25) == 2
    assert scorer.percentile([0, 10], 2.5) == pytest.approx(0.25)


def test_agent_equal_to_baseline_gets_exactly_zero():
    answers = [ans(f"c{i}", "answered", "not_enough_information") for i in range(7)]
    labels = [lab(f"c{i}", i % 2 == 0) for i in range(7)]
    s = scorer.score(answers, labels, HISTORY)
    assert (s["diff_mean"], s["diff_low"], s["diff_high"]) == (0, 0, 0)
    assert s["beats_baseline"] is False


def test_beats_baseline_only_when_upper_end_below_zero():
    answers = [ans(f"c{i}", "answered", "appeal", 1.0 if i % 2 == 0 else 0.0) for i in range(30)]
    labels = [lab(f"c{i}", i % 2 == 0) for i in range(30)]
    s = scorer.score(answers, labels, HISTORY)
    assert s["diff_high"] < 0
    assert s["beats_baseline"] is True
