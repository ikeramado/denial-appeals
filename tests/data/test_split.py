import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from denial_appeals.data import split as sp

FIXTURE = Path(__file__).parent.parent / "fixtures" / "imr_synthetic.jsonl"


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _raw(tmp_path: Path, rows: list[dict]) -> Path:
    raw = tmp_path / "raw.jsonl"
    raw.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return raw


def _row(ref="SYN9", year=2024, det="Upheld Decision", findings="x", **kw):
    row = {
        "_id": 1,
        "ReferenceID": ref,
        "ReportYear": str(year),
        "TreatmentSubCategory": "S",
        "AgeRange": "65+",
        "Determination": det,
        "Findings": findings,
    }
    row.update(kw)
    return row


@pytest.fixture
def result(tmp_path):
    out = tmp_path / "split"
    return sp.split(FIXTURE, out), out


def test_fixture_ids_all_start_with_syn():
    rows = _lines(FIXTURE)
    assert len(rows) >= 40
    assert all(r["ReferenceID"].startswith("SYN") for r in rows)
    assert {int(r["ReportYear"]) for r in rows} == {2022, 2023, 2024, 2025, 2026}


def test_split_files_and_keys(result):
    summary, out = result
    for part in ("dev", "holdout"):
        cases = _lines(out / "cases" / f"{part}.jsonl")
        labels = _lines(out / "labels" / f"{part}.jsonl")
        assert cases and labels
        assert all(
            set(c) == {"case_id", "year", "subcategory", "age_range", "findings"} for c in cases
        )
        assert all(isinstance(c["year"], int) for c in cases)
        assert all(set(x) == {"case_id", "year", "overturned", "label_conflict"} for x in labels)
        assert all(isinstance(x["overturned"], bool) for x in labels)
        assert all(isinstance(x["label_conflict"], bool) for x in labels)
        ids = [c["case_id"] for c in cases]
        assert ids == sorted(ids)
        assert ids == [x["case_id"] for x in labels]
    assert {c["year"] for c in _lines(out / "cases" / "dev.jsonl")} == {2024}
    holdout_years = {c["year"] for c in _lines(out / "cases" / "holdout.jsonl")}
    assert holdout_years == {2025, 2026}
    assert min(holdout_years) >= 2025
    history = _lines(out / "history.jsonl")
    assert history == [
        {"year": 2022, "total": 8, "overturned": 4},
        {"year": 2023, "total": 8, "overturned": 4},
        {"year": 2024, "total": 11, "overturned": 5},
    ]
    assert summary["dev"] == 11
    assert summary["holdout"] == 18


def test_split_taken_fields(tmp_path):
    out = tmp_path / "o"
    sp.split(_raw(tmp_path, [_row(year=2025, findings="F")]), out)
    assert _lines(out / "cases" / "holdout.jsonl") == [
        {"case_id": "SYN9", "year": 2025, "subcategory": "S", "age_range": "65+", "findings": "F"}
    ]


def test_cases_hold_nothing_from_determination(tmp_path):
    det = "Upheld Decision of Health Plan"
    out = tmp_path / "o"
    sp.split(_raw(tmp_path, [_row(det=det, year=2024), _row("SYN8", 2025, det)]), out)
    for part in ("dev", "holdout"):
        text = (out / "cases" / f"{part}.jsonl").read_text()
        assert text
        assert "Determination" not in text
        assert det not in text
        assert "overturned" not in text
    assert _lines(out / "labels" / "dev.jsonl")[0]["overturned"] is False


def test_unknown_determination_raises(tmp_path):
    with pytest.raises(ValueError):
        sp.split(_raw(tmp_path, [_row(det="Withdrawn")]), tmp_path / "o")


def test_held_out_before_2025_fails_split_guard(tmp_path):
    out = tmp_path / "o"
    sp.split(_raw(tmp_path, [_row("A", 2023), _row("B", 2024), _row("C", 2025)]), out)
    assert [c["case_id"] for c in _lines(out / "cases" / "holdout.jsonl")] == ["C"]
    assert [c["case_id"] for c in _lines(out / "cases" / "dev.jsonl")] == ["B"]


@pytest.mark.parametrize(
    "det,text,expected",
    [
        ("Upheld X", "a Final Result: the denial is overturned. Credentials: z", True),
        ("Overturned X", "a FINAL RESULT :  upheld. Credentials: z", True),
        ("Overturned X", "a final result:The plan's decision is upheld", True),
        ("Overturned X", "Final Result: they uphold it", True),
        ("Overturned X", "Final Result: the denial is overturned. Credentials: z", False),
        ("Upheld X", "Final Result: upheld. Credentials: overturned", False),
        ("Upheld X", "Final Result: overturned and upheld. Credentials: z", False),
        ("Upheld X", "Final Result: nothing decided. Credentials: overturned", False),
        ("Upheld X", "overturned, but no marker", False),
    ],
)
def test_label_conflict(tmp_path, det, text, expected):
    out = tmp_path / "o"
    sp.split(_raw(tmp_path, [_row(det=det, findings=text)]), out)
    label = _lines(out / "labels" / "dev.jsonl")[0]
    assert label["label_conflict"] is expected
    assert label["overturned"] is det.startswith("Overturned")


def test_duplicates_and_summary(result):
    summary, out = result
    ids = [c["case_id"] for p in ("dev", "holdout") for c in _lines(out / "cases" / f"{p}.jsonl")]
    assert ids.count("SYN0200") == 1
    assert "SYN0300" not in ids
    assert summary == {
        "dev": 11,
        "holdout": 18,
        "history": 3,
        "duplicates_merged": 1,
        "duplicates_dropped": 2,
        "label_conflicts": 1,
    }


def test_same_id_differing_rows_all_left_out(tmp_path):
    rows = [
        _row("D", 2024, _id=1),
        _row("D", 2024, _id=2, AgeRange="19-30"),
        _row("D", 2024, _id=3),
    ]
    out = tmp_path / "o"
    summary = sp.split(_raw(tmp_path, rows), out)
    assert _lines(out / "cases" / "dev.jsonl") == []
    assert summary["duplicates_dropped"] == 3
    assert summary["duplicates_merged"] == 0


def test_defaults_and_module_run(tmp_path):
    assert sp.DEFAULT_RAW == Path("data/raw/imr.jsonl")
    assert sp.DEFAULT_OUT == Path("data/split")
    raw = tmp_path / "data" / "raw"
    raw.mkdir(parents=True)
    (raw / "imr.jsonl").write_bytes(FIXTURE.read_bytes())
    env = dict(os.environ, PYTHONPATH=str(Path(sp.__file__).parents[2]))
    done = subprocess.run(
        [sys.executable, "-m", "denial_appeals.data.split"],
        check=False,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "data" / "split" / "cases" / "dev.jsonl").exists()
    assert (tmp_path / "data" / "split" / "history.jsonl").exists()


def test_failed_split_leaves_earlier_file(tmp_path):
    out = tmp_path / "o"
    sp.split(_raw(tmp_path, [_row()]), out)
    before = (out / "cases" / "dev.jsonl").read_text()
    with pytest.raises(ValueError):
        sp.split(_raw(tmp_path, [_row(det="Other")]), out)
    assert (out / "cases" / "dev.jsonl").read_text() == before


def test_a_null_findings_splits_without_a_conflict(tmp_path):
    out = tmp_path / "o"
    summary = sp.split(_raw(tmp_path, [_row(findings=None, TreatmentSubCategory=None)]), out)
    assert summary["dev"] == 1
    assert summary["label_conflicts"] == 0
    assert _lines(out / "cases" / "dev.jsonl")[0]["findings"] is None
    assert _lines(out / "labels" / "dev.jsonl")[0]["label_conflict"] is False


def test_a_null_determination_raises(tmp_path):
    with pytest.raises(ValueError):
        sp.split(_raw(tmp_path, [_row(det=None)]), tmp_path / "o")


def test_main_reports_a_null_year_without_a_traceback(tmp_path, capsys):
    raw = _raw(tmp_path, [_row(ReportYear=None)])
    assert sp.main([str(raw), str(tmp_path / "o")]) == 1
    assert "split failed" in capsys.readouterr().err


def test_main_reports_a_missing_raw_file_without_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert sp.main([]) == 1
    assert "split failed" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()
