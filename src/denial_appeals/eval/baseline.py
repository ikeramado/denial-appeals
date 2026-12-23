"""The baseline: the overturn rate of the last year, and of all years."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Rates:
    last_year: float
    all_years: float


def rates(history: list[dict]) -> Rates:
    if not history:
        raise ValueError("history is empty")
    for row in history:
        for key in ("year", "total", "overturned"):
            if isinstance(row[key], bool) or not isinstance(row[key], int):
                raise TypeError(f"{key} of a history row is not an integer: {row[key]!r}")
        if row["total"] <= 0:
            raise ValueError(f"year {row['year']} has no cases")
    latest = max(history, key=lambda row: row["year"])
    total = sum(row["total"] for row in history)
    overturned = sum(row["overturned"] for row in history)
    return Rates(latest["overturned"] / latest["total"], overturned / total)
