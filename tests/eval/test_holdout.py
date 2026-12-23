import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from denial_appeals.eval import holdout

SRC = str(Path(__file__).resolve().parents[2] / "src")

HISTORY = [
    {"year": 2022, "total": 20, "overturned": 4},
    {"year": 2024, "total": 10, "overturned": 8},
]
ANSWERS = [
    {"case_id": "c1", "status": "answered", "answer": "appeal", "probability": 0.9},
    {"case_id": "c2", "status": "answered", "answer": "do_not_appeal", "probability": 0.2},
    {"case_id": "c3", "status": "failed", "answer": None, "probability": None},
    {"case_id": "c4", "status": "excluded", "answer": None, "probability": None},
]
LABELS = [
    {"case_id": "c1", "year": 2025, "overturned": True, "label_conflict": False},
    {"case_id": "c2", "year": 2025, "overturned": False, "label_conflict": True},
    {"case_id": "c3", "year": 2025, "overturned": True, "label_conflict": False},
    {"case_id": "c4", "year": 2025, "overturned": True, "label_conflict": False},
]


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def run(*args):
    env = {**os.environ, "PYTHONPATH": SRC}
    cmd = [sys.executable, "-m", *args]
    return subprocess.run(cmd, check=False, env=env, capture_output=True, text=True)


def make_folder(tmp_path, expected):
    tmp_path.mkdir(exist_ok=True)
    write_jsonl(tmp_path / "answers.jsonl", ANSWERS)
    write_jsonl(tmp_path / "labels.jsonl", LABELS)
    write_jsonl(tmp_path / "history.jsonl", HISTORY)
    (tmp_path / "expected.json").write_text(json.dumps(expected))
    return str(tmp_path)


def test_matching_expected_exits_zero(tmp_path):
    # scored: c1 (.9, y=1), c2 (.2, y=0), c3 failed so .8 (y=1); c4 excluded.
    # agent Brier terms .01 .04 .04 -> 0.09 / 3 = 0.03; coverage 2 of 3.
    expected = {
        "n": 3,
        "excluded": 1,
        "failed": 1,
        "abstained": 0,
        "label_conflicts": 1,
        "coverage": 2 / 3,
        "agent_brier": (0.01 + 0.04 + 0.04) / 3,
        "last_year_rate": 0.8,
        "all_years_rate": 0.4,
        "beats_baseline": False,
    }
    done = run("denial_appeals.eval.holdout", make_folder(tmp_path, expected))
    assert done.returncode == 0, done.stderr


def test_number_within_tolerance_passes_and_beyond_fails(tmp_path):
    folder = make_folder(tmp_path, {"agent_brier": 0.03 + 1e-7})
    assert run("denial_appeals.eval.holdout", folder).returncode == 0
    (tmp_path / "expected.json").write_text(json.dumps({"agent_brier": 0.03 + 1e-5}))
    assert run("denial_appeals.eval.holdout", folder).returncode != 0


def test_a_differing_key_exits_non_zero(tmp_path):
    folder = make_folder(tmp_path, {"n": 4})
    assert run("denial_appeals.eval.holdout", folder).returncode != 0


def test_unknown_key_exits_non_zero(tmp_path):
    folder = make_folder(tmp_path, {"n": 3, "bogus": 1})
    assert run("denial_appeals.eval.holdout", folder).returncode != 0


@pytest.mark.parametrize(
    "name", ["answers.jsonl", "labels.jsonl", "history.jsonl", "expected.json"]
)
def test_missing_file_exits_non_zero(tmp_path, name):
    folder = make_folder(tmp_path, {"n": 3})
    (tmp_path / name).unlink()
    assert run("denial_appeals.eval.holdout", folder).returncode != 0


def run_check(tmp_path, body, name="check.py", **more):
    folder = tmp_path / "scenario"
    folder.mkdir()
    (folder / name).write_text(body)
    for other, text in more.items():
        (folder / f"{other}.py").write_text(text)
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("the project's own file")
    env = {**os.environ, "PYTHONPATH": SRC}
    cmd = [sys.executable, "-m", "denial_appeals.eval.holdout", "../scenario"]
    return subprocess.run(
        cmd, check=False, env=env, cwd=project, capture_output=True, text=True
    )


@pytest.mark.parametrize("name", ["check.py", "run.py"])
def test_a_script_runs_from_the_project_and_imports_the_package(tmp_path, name):
    body = "import denial_appeals.eval.scorer\nprint(open('README.md').read())\n"
    done = run_check(tmp_path, body, name)
    assert done.returncode == 0, done.stderr
    assert "the project's own file" in done.stdout


@pytest.mark.parametrize("body", ["import sys; sys.exit(1)", "raise ValueError('x')", "import no_x"])
@pytest.mark.parametrize("name", ["check.py", "run.py"])
def test_a_failing_script_exits_non_zero(tmp_path, body, name):
    assert run_check(tmp_path, body, name).returncode == 1


def test_a_pytest_scenario_runs_from_the_project(tmp_path):
    body = (
        "from denial_appeals.eval import scorer\n"
        "def test_it(tmp_path):\n"
        "    assert scorer.SEED and 'own file' in open('README.md').read()\n"
    )
    done = run_check(tmp_path, body, "test_shape.py")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout
    assert [p.name for p in (tmp_path / "scenario").iterdir()] == ["test_shape.py"]


@pytest.mark.parametrize("body", ["def test_it():\n    assert False\n", "import no_x\n", ""])
def test_a_failing_or_empty_pytest_scenario_exits_non_zero(tmp_path, body):
    assert run_check(tmp_path, body, "test_shape.py").returncode == 1


def test_a_folder_with_both_kinds_must_pass_both(tmp_path):
    bad = "def test_it():\n    assert False\n"
    assert run_check(tmp_path, "print('ok')", test_shape=bad).returncode == 1


def test_a_script_that_does_not_end_is_refused(tmp_path, monkeypatch, capsys):
    (tmp_path / "check.py").write_text("import time; time.sleep(60)")
    monkeypatch.setattr(holdout, "TIMEOUT", 0.5)
    assert holdout.main([str(tmp_path)]) == 1
    assert "no end after" in capsys.readouterr().err


def test_score_command_writes_report_and_score(tmp_path):
    folder = make_folder(tmp_path / "in", {})
    out = tmp_path / "out"
    done = run(
        "denial_appeals.eval.score",
        "--answers",
        f"{folder}/answers.jsonl",
        "--labels",
        f"{folder}/labels.jsonl",
        "--history",
        f"{folder}/history.jsonl",
        "--out",
        str(out),
    )
    assert done.returncode == 0, done.stderr
    score = json.loads((out / "score.json").read_text())
    assert score["n"] == 3
    assert set(score) >= {"diff_low", "diff_high", "beats_baseline", "all_years_accuracy"}
    first = (out / "report.md").read_text().splitlines()[0]
    assert "baseline" in first
    assert done.stdout == (out / "report.md").read_text()


def test_score_command_refuses_with_no_output(tmp_path):
    folder = make_folder(tmp_path / "in", {})
    write_jsonl(tmp_path / "in" / "labels.jsonl", LABELS[:3])
    out = tmp_path / "out"
    done = run(
        "denial_appeals.eval.score",
        "--answers",
        f"{folder}/answers.jsonl",
        "--labels",
        f"{folder}/labels.jsonl",
        "--history",
        f"{folder}/history.jsonl",
        "--out",
        str(out),
    )
    assert done.returncode != 0
    assert "c4" in done.stderr
    assert done.stdout == ""
    assert not (out / "report.md").exists()
    assert not (out / "score.json").exists()


def test_score_command_leaves_nothing_when_the_second_write_fails(tmp_path):
    folder = make_folder(tmp_path / "in", {})
    out = tmp_path / "out"
    (out / "report.md").mkdir(parents=True)  # a directory in the way: the rename fails
    done = run(
        "denial_appeals.eval.score",
        "--answers",
        f"{folder}/answers.jsonl",
        "--labels",
        f"{folder}/labels.jsonl",
        "--history",
        f"{folder}/history.jsonl",
        "--out",
        str(out),
    )
    assert done.returncode == 1
    assert done.stderr.startswith("refused:")
    assert "Traceback" not in done.stderr
    assert sorted(p.name for p in out.iterdir()) == ["report.md"]
