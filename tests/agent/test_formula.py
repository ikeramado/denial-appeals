import json
import math
import random

import pytest

from denial_appeals.agent import fit, formula, measure
from denial_appeals.agent.judge import APPEAL, NOT_ENOUGH
from denial_appeals.facts.schema import Facts

SMALL = {
    "start": -0.5,
    "points": {"asthma": 1.0, "severe": 0.5, "failed": 0.75, "prior_treatments>=1": 0.25},
    "bands": [
        {"from": 0.0, "to": 0.5, "cases": 10, "won": 4},
        {"from": 0.5, "to": 1.0000001, "cases": 20, "won": 18},
    ],
}


def facts(**changes):
    base = {
        "case_id": "c1",
        "age_range": None,
        "requested_service": "Drug Zeta",
        "diagnosis": "severe asthma",
        "prior_treatments": ("Drug Alpha failed",),
    }
    return Facts(**(base | changes))


def test_the_probability_is_the_formula_of_the_start_and_the_points():
    got = formula.judge(facts(), SMALL)
    assert [(p.fact, p.points) for p in got.points] == [
        ("requested_service", 0.0),
        ("diagnosis", 1.5),
        ("prior_treatments", 1.0),
    ]
    assert got.probability == pytest.approx(1 / (1 + math.exp(-(-0.5 + 1.5 + 1.0))))
    assert got.answer == APPEAL
    assert formula.judge(facts(), SMALL) == got


def test_a_word_counts_once_and_only_where_it_is_first():
    twice = facts(prior_treatments=("severe asthma failed", "asthma failed"))
    got = formula.judge(twice, SMALL)
    assert [p.points for p in got.points] == [0.0, 1.5, 1.0, 0.0]


def test_a_short_form_gives_the_points_of_the_words_it_stands_for():
    chances = {
        formula.judge(facts(diagnosis=text)).probability
        for text in ("MS", "multiple sclerosis", "multiple sclerosis (MS)")
    }
    assert len(chances) == 1
    assert formula.words("Ms. Roe has MS") == ["roe", "multiple", "sclerosis"]


def test_a_low_chance_is_left_to_a_person_and_never_advised_against():
    low = {**SMALL, "start": -9.0}
    got = formula.judge(facts(), low)
    assert got.probability < 0.01
    assert got.answer == formula.PERSON_DECIDES


@pytest.mark.parametrize(
    "missing",
    [
        {"diagnosis": None},
        {"requested_service": None},
        {"prior_treatments": (), "diagnosis": "asthma never seen"},
    ],
)
def test_too_few_facts_give_no_answer(missing):
    assert formula.judge(facts(**missing), SMALL).answer == NOT_ENOUGH


def test_every_probability_has_the_band_it_is_in():
    assert formula.band(0.0, SMALL)["cases"] == 10
    assert formula.band(0.5, SMALL)["cases"] == 20
    assert formula.band(1.0, SMALL)["cases"] == 20
    for p in (0.0, 0.3, 0.5, 0.69, 0.9, 1.0):
        assert formula.band(p)["cases"] >= 40  # the committed formula


def test_large_scores_do_not_overflow():
    assert formula.probability(5000) == 1
    assert formula.probability(-5000) == 0


def test_the_fit_finds_the_rates_the_cases_were_made_with():
    draw = random.Random(1)
    rows = [["helps"] if i % 2 else ["hurts"] for i in range(4000)]
    won = [int(draw.random() < (0.9 if r == ["helps"] else 0.3)) for r in rows]
    made = fit.fit(rows, won)
    for name, rate in (("helps", 0.9), ("hurts", 0.3)):
        got = formula.probability(made["start"] + made["points"][name])
        assert got == pytest.approx(rate, abs=0.03)


def test_a_rare_word_gets_no_points():
    rows = [["often"]] * 50 + [["rare"]] * (fit.MIN_CASES - 1)
    made = fit.fit(rows, [1, 0] * (len(rows) // 2))
    assert set(made["points"]) == {"often"}


@pytest.mark.parametrize("won", [[], [1] * 10, [0] * 10])
def test_the_fit_refuses_cases_with_nothing_to_learn_from(won):
    with pytest.raises(ValueError, match="learn"):
        fit.fit([["a"]] * len(won), won)


def test_the_command_says_so_when_every_case_was_won(tmp_path, capsys):
    rows = [
        {"case_id": f"c{i}", "status": "ok", "facts": facts(case_id=f"c{i}").to_dict()}
        for i in range(10)
    ]
    labels = [{"case_id": f"c{i}", "year": 2024, "overturned": True} for i in range(10)]
    for name, lines in (("facts", rows), ("labels", labels)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in lines))
    out = tmp_path / "formula.json"
    args = ["--facts", str(tmp_path / "facts"), "--labels", str(tmp_path / "labels")]
    assert fit.main([*args, "--through", "2025", "--out", str(out)]) == 1
    assert "cannot fit the formula" in capsys.readouterr().err
    assert not out.exists()


def test_the_command_learns_up_to_the_year_and_measures_on_the_later_ones(tmp_path, capsys):
    rows, labels = [], []
    for i in range(120):
        won = i % 3 != 0
        text = "severe asthma with failed inhaler" if won else "mild seasonal sneezing"
        own = facts(case_id=f"c{i}", diagnosis=text, prior_treatments=())
        rows.append({"case_id": f"c{i}", "status": "ok", "facts": own.to_dict()})
        labels.append({"case_id": f"c{i}", "year": 2024 if i < 90 else 2026, "overturned": won})
    rows.append({"case_id": "c999", "status": "excluded", "facts": None})
    for name, lines in (("facts", rows), ("labels", labels)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in lines))
    out = tmp_path / "formula.json"
    given = ["--facts", str(tmp_path / "facts"), "--labels", str(tmp_path / "labels")]
    assert fit.main([*given, "--through", "2025", "--out", str(out)]) == 0
    made = json.loads(out.read_text())
    assert made["learned_from"] == 90 and made["left_out"]["cases"] == 90
    assert made["tested_all"] == {**made["tested_all"], "cases": 30, "won": 20, "right": 1.0}
    assert sum(b["cases"] for b in made["bands"]) == 90
    # A later case never teaches: with other results in 2026 the points are the same.
    for row in labels[90:]:
        row["overturned"] = not row["overturned"]
    (tmp_path / "labels").write_text("".join(json.dumps(r) + "\n" for r in labels))
    fit.main([*given, "--through", "2025", "--out", str(out)])
    assert json.loads(out.read_text())["points"] == made["points"]


def test_the_measure_compares_the_formula_with_one_probability_for_all(tmp_path, capsys):
    rows = [
        {"case_id": "a", "status": "ok", "facts": facts(case_id="a").to_dict()},
        {"case_id": "b", "status": "ok", "facts": facts(case_id="b").to_dict()},
        {"case_id": "c", "status": "excluded", "facts": None},
    ]
    labels = [{"case_id": c, "overturned": c != "b"} for c in "abc"]
    for name, lines in (("facts", rows), ("labels", labels)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in lines))
    given = ["--facts", str(tmp_path / "facts"), "--labels", str(tmp_path / "labels")]
    assert measure.main([*given, "--base", "0.7"]) == 0
    lines = capsys.readouterr().out.splitlines()
    p = formula.judge(facts()).probability
    got = json.loads(lines[0].removeprefix("formula "))
    assert got["cases"] == 2 and got["won"] == 1
    assert got["brier"] == round(((p - 1) ** 2 + p**2) / 2, 4)
    base = json.loads(lines[1].removeprefix("base "))
    assert base == {"cases": 2, "won": 1, "brier": 0.29, "right": 0.5}
    assert len([x for x in lines if x.startswith("band ")]) == len(formula.model()["bands"])


def test_the_measure_names_a_case_with_no_label_and_returns_one(tmp_path, capsys):
    rows = [{"case_id": c, "status": "ok", "facts": facts(case_id=c).to_dict()} for c in "ab"]
    labels = [{"case_id": "a", "overturned": True}]
    for name, lines in (("facts", rows), ("labels", labels)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in lines))
    given = ["--facts", str(tmp_path / "facts"), "--labels", str(tmp_path / "labels")]
    assert measure.main([*given, "--base", "0.7"]) == 1
    captured = capsys.readouterr()
    assert "no label for case_id b" in captured.err
    assert captured.out == ""
