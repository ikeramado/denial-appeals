"""The age range of a person on a day, as the case form lists it."""

from datetime import date

from denial_appeals.web.store import AGE_RANGES


def age_range(birth_date: date, today: date) -> str:
    """The value of AGE_RANGES that holds the age in whole years on `today`."""
    years = today.year - birth_date.year
    if (today.month, today.day) < (birth_date.month, birth_date.day):
        years -= 1
    if years < 0:
        raise ValueError("The birth date is after today.")
    for label, top in zip(AGE_RANGES, (10, 20, 30, 40, 50, 64)):
        if years <= top:
            return label
    return AGE_RANGES[-1]
