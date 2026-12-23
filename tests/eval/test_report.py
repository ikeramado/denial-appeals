import pytest

from denial_appeals.eval import report

BASE = {
    "n": 5,
    "excluded": 1,
    "failed": 2,
    "abstained": 3,
    "label_conflicts": 4,
    "coverage": 0.6,
    "agent_brier": 0.2,
    "agent_accuracy": 0.6,
    "last_year_rate": 0.8,
    "last_year_brier": 0.4,
    "last_year_accuracy": 0.4,
    "all_years_rate": 0.4,
    "all_years_brier": 0.24,
    "all_years_accuracy": 0.6,
    "diff_mean": -0.1,
    "diff_low": -0.3,
    "diff_high": -0.01,
    "beats_baseline": True,
}


def first_line(high):
    return report.render({**BASE, "diff_high": high}).splitlines()[0]


def test_beat_only_when_upper_end_below_zero():
    assert first_line(-0.01) == report.BEAT
    assert "beat the baseline" in first_line(-0.01)
    assert "did not beat" not in first_line(-0.01)


@pytest.mark.parametrize("high", [0, 0.0, 0.01, 1.5])
def test_not_beat_otherwise_zero_included(high):
    line = first_line(high)
    assert line == report.NOT_BEAT
    assert "did not beat the baseline" in line


def test_report_ignores_a_stale_beats_flag():
    text = report.render({**BASE, "diff_high": 0, "beats_baseline": True})
    assert text.splitlines()[0] == report.NOT_BEAT


def test_report_always_states_the_limits_and_counts():
    for high in (-0.5, 0, 0.5):
        text = report.render({**BASE, "diff_high": high})
        limits = text.split("## Limits")[1]
        assert "public and may be in the model's training data" in limits
        assert "overall rate and a few held-out results were seen while planning" in limits
        assert "reached external review" in limits
        assert "`label_conflict` means" in limits
        counts = text.split("## Counts")[1].split("## Limits")[0]
        for line in ("Excluded: 1", "Failed: 2", "Abstained: 3", "Label conflicts: 4"):
            assert line in counts
