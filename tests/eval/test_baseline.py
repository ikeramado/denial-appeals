import pytest

from denial_appeals.eval import baseline

HISTORY = [
    {"year": 2023, "total": 10, "overturned": 6},
    {"year": 2022, "total": 20, "overturned": 4},
    {"year": 2024, "total": 10, "overturned": 8},
]


def test_last_year_is_the_latest_years_rate():
    assert baseline.rates(HISTORY).last_year == pytest.approx(0.8)


def test_all_years_is_pooled_not_the_mean_of_yearly_rates():
    got = baseline.rates(HISTORY).all_years
    assert got == pytest.approx(18 / 40)
    assert got != pytest.approx((0.2 + 0.6 + 0.8) / 3)


def test_empty_history_raises():
    with pytest.raises(ValueError):
        baseline.rates([])


def test_non_integer_history_raises():
    with pytest.raises(TypeError):
        baseline.rates([{"year": "2024", "total": 10, "overturned": 8}])


def test_year_with_no_cases_raises():
    with pytest.raises(ValueError):
        baseline.rates(HISTORY + [{"year": 2021, "total": 0, "overturned": 0}])
