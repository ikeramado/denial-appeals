from datetime import date

import pytest

from denial_appeals.ehr.age import age_range
from denial_appeals.web.store import AGE_RANGES

TODAY = date(2026, 12, 22)


def born_years_ago(years: int) -> date:
    return date(TODAY.year - years, TODAY.month, TODAY.day)


@pytest.mark.parametrize(
    ("years", "expected"),
    [
        (0, "0 to 10"),
        (10, "0 to 10"),
        (11, "11 to 20"),
        (20, "11 to 20"),
        (21, "21 to 30"),
        (30, "21 to 30"),
        (31, "31 to 40"),
        (40, "31 to 40"),
        (41, "41 to 50"),
        (50, "41 to 50"),
        (51, "51 to 64"),
        (64, "51 to 64"),
        (65, "65+"),
        (110, "65+"),
    ],
)
def test_age_range_at_both_edges_of_every_range(years, expected):
    assert age_range(born_years_ago(years), TODAY) == expected
    assert expected in AGE_RANGES


def test_every_range_is_given_by_some_age():
    given = {age_range(born_years_ago(y), TODAY) for y in range(100)}
    assert given == set(AGE_RANGES)


def test_age_range_the_day_before_and_the_day_of_a_birthday():
    birth = date(1960, 12, 23)  # turns 66 tomorrow: still 65
    assert age_range(birth, TODAY) == "65+"
    birth = date(1961, 12, 23)  # turns 65 tomorrow: still 64
    assert age_range(birth, TODAY) == "51 to 64"
    assert age_range(date(1961, 12, 22), TODAY) == "65+"  # turns 65 today
    assert age_range(date(2015, 12, 23), TODAY) == "0 to 10"  # 10, turns 11 tomorrow
    assert age_range(date(2015, 12, 22), TODAY) == "11 to 20"  # turns 11 today
    assert age_range(date(1995, 12, 23), TODAY) == "21 to 30"  # 30, turns 31 tomorrow
    assert age_range(date(1995, 12, 22), TODAY) == "31 to 40"  # turns 31 today


def test_age_range_the_day_before_a_birthday_that_crosses_a_range():
    assert age_range(date(2005, 12, 23), TODAY) == "11 to 20"  # 20, turns 21 tomorrow
    assert age_range(date(2005, 12, 22), TODAY) == "21 to 30"  # turns 21 today


def test_age_range_refuses_a_birth_date_after_today():
    with pytest.raises(ValueError):
        age_range(date(2027, 1, 1), TODAY)
