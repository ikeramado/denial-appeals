import json
import random
import subprocess
import sys

import pytest

from denial_appeals.eval import leak_probe as lp

VOCAB = [f"w{i}" for i in range(60)]


def make_items(n, seed=1, planted=None, words=12):
    rng = random.Random(seed)
    items = []
    for i in range(n):
        label = i % 2 == 0
        text = " ".join(rng.choice(VOCAB) for _ in range(words)) + f" id{i}"
        if planted and label:
            text += " " + planted
        items.append((f"c{i}", text, label))
    return items


def test_each_case_is_predicted_by_a_model_that_did_not_train_on_it():
    items = make_items(53)
    trained = []
    scored = []

    class Spy(lp.NaiveBayes):
        def __init__(self, train_items):
            super().__init__(train_items)
            self.ids = {it[0] for it in train_items}
            trained.append(self.ids)

        def score(self, text):
            case_id = "c" + text.split("id")[-1]
            scored.append((case_id, self.ids))
            return super().score(text)

    lp.cross_validate(items, train=Spy)
    assert len(trained) == 5
    assert len(scored) == len(items)
    assert {c for c, _ in scored} == {it[0] for it in items}
    for case_id, ids in scored:
        assert case_id not in ids
        assert len(ids) < len(items)


def test_five_folds_with_a_fixed_seed_cover_every_case_once():
    a = lp.folds(53)
    assert len(a) == 5
    assert sorted(i for f in a for i in f) == list(range(53))
    assert a == lp.folds(53)


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def facts_line(case_id, **kw):
    f = {"case_id": case_id, "age_range": "19-30"}
    f.update(kw)
    return {"case_id": case_id, "status": "ok", "error": None, "facts": f, "dropped": []}


def make_files(tmp_path, n=40, holdout=None, extra_year=None):
    rng = random.Random(3)
    cases, labels, facts = [], [], []
    for i in range(n):
        cid = f"D{i}"
        over = i % 2 == 0
        word = "alpha" if over else "beta"
        cases.append({"case_id": cid, "year": 2024, "findings": f"{word} text {rng.random()}"})
        labels.append({"case_id": cid, "year": 2024, "overturned": over})
        facts.append(facts_line(cid, diagnosis=f"{word} {rng.choice(VOCAB)}"))
    if extra_year:
        cases.append({"case_id": "OLD", "year": 2023, "findings": "old"})
        labels.append({"case_id": "OLD", "year": 2023, "overturned": True})
        facts.append(facts_line("OLD", diagnosis="old"))
    paths = {k: tmp_path / f"{k}.jsonl" for k in ("cases", "labels", "facts", "hold")}
    write(paths["cases"], cases)
    write(paths["labels"], labels)
    write(paths["facts"], facts)
    write(
        paths["hold"], holdout if holdout is not None else [facts_line("H1", diagnosis="knee pain")]
    )
    return paths


def argv(p, out):
    return [
        "--dev-facts", str(p["facts"]),
        "--dev-cases", str(p["cases"]),
        "--dev-labels", str(p["labels"]),
        "--holdout-facts", str(p["hold"]),
        "--out", str(out),
    ]  # fmt: skip


def test_probe_uses_the_2024_cases_only(tmp_path):
    p = make_files(tmp_path, n=40, extra_year=True)
    on_facts, on_text = lp.dev_items(p["facts"], p["cases"], p["labels"])
    assert len(on_facts) == len(on_text) == 40
    assert "OLD" not in {i for i, _, _ in on_facts}
    assert [i for i, _, _ in on_facts] == [i for i, _, _ in on_text]


def test_report_gives_facts_and_full_text_side_by_side(tmp_path):
    p = make_files(tmp_path)
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) == 0
    report = out.read_text()
    facts_part, text_part = report.split("## Full text (uncut findings)")
    assert facts_part.count("accuracy:") == 1
    assert facts_part.count("area under the ROC curve:") == 1
    assert "share of the larger class: 50.0%" in facts_part
    assert "share of the larger class: 50.0%" in text_part.split("## Lexicon gate")[0]
    assert text_part.count("area under the ROC curve:") == 1
    for part in (facts_part, text_part):
        assert "top 20 words for overturned: alpha" in part
        assert "top 20 words for upheld: beta" in part


def test_top_words_are_twenty_per_result():
    m = lp.measure(make_items(100))
    assert len(m["top_overturned"]) == 20
    assert len(m["top_upheld"]) == 20


def test_planted_word_gives_a_high_area_and_tops_the_words():
    m = lp.measure(make_items(100, planted="zzplant", words=3))
    assert m["auc"] > 0.95
    assert "zzplant" in m["top_overturned"]
    assert "zzplant" not in m["top_upheld"]


def test_shuffled_results_give_an_area_near_chance():
    items = make_items(300, planted="zzplant")
    labels = [it[2] for it in items]
    random.Random(7).shuffle(labels)
    shuffled = [(c, t, y) for (c, t, _), y in zip(items, labels)]
    assert len(shuffled) >= 200
    assert 0.35 < lp.measure(shuffled)["auc"] < 0.65


def test_auc_counts_ties_half():
    assert lp.auc([1, 2, 3, 4], [False, False, True, True]) == 1.0
    assert lp.auc([1, 1, 1, 1], [False, True, False, True]) == 0.5


HIT = facts_line("H2", diagnosis="knee pain", history=["was medically necessary"])


def test_gate_lists_case_field_and_term_and_exits_nonzero(tmp_path, capsys):
    p = make_files(tmp_path, holdout=[facts_line("H1", diagnosis="knee"), HIT])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    err = capsys.readouterr().err
    assert "case_id H2, field history, term medically necessary" in err
    assert "case_id H1" not in err
    assert "case_id H2, field history, term medically necessary" in out.read_text()


def test_gate_reads_every_field_of_every_case():
    fields = {
        "age_range": "reviewer",
        "requested_service": "upheld",
        "diagnosis": "justified",
        "history": ["x", "thus"],
        "prior_treatments": ["x", "warranted"],
        "plan_denial_reason": "experimental",
    }
    lines = [facts_line(f"H{i}", **{k: v}) for i, (k, v) in enumerate(fields.items())]
    hits = lp.gate({line["case_id"]: line["facts"] for line in lines})
    assert len(hits) == len(fields)
    assert {(c, f) for c, f, _ in hits} == {(f"H{i}", k) for i, k in enumerate(fields)}


def test_zero_hits_exits_zero_and_writes_the_report(tmp_path):
    p = make_files(tmp_path)
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) == 0
    assert "PASSED: zero hits" in out.read_text()


def test_report_is_written_in_both_cases_and_ends_with_the_person_line(tmp_path):
    for holdout in ([facts_line("H1", diagnosis="knee")], [HIT]):
        p = make_files(tmp_path, holdout=holdout)
        out = tmp_path / "r.md"
        out.unlink(missing_ok=True)
        lp.main(argv(p, out))
        lines = out.read_text().rstrip("\n").splitlines()
        assert lines[-1] == "A person must read this report before any result is published."


@pytest.mark.parametrize("holdout,code", [([facts_line("H1", diagnosis="knee")], 0), ([HIT], 1)])
def test_python_m_writes_the_report_in_both_cases(tmp_path, holdout, code):
    p = make_files(tmp_path, holdout=holdout)
    out = tmp_path / "sub" / "r.md"
    cmd = [sys.executable, "-m", "denial_appeals.eval.leak_probe", *argv(p, out)]
    done = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=120)
    assert done.returncode == code, done.stderr
    lines = out.read_text().rstrip("\n").splitlines()
    assert lines[0] == "# Leak probe"
    assert lines[-1] == "A person must read this report before any result is published."
    assert ("case_id H2, field history, term medically necessary" in done.stderr) == bool(code)


def test_command_has_no_option_for_a_held_out_label(tmp_path):
    p = make_files(tmp_path)
    with pytest.raises(SystemExit):
        lp.main(argv(p, tmp_path / "r.md") + ["--holdout-labels", "x"])


def test_a_hit_in_the_first_of_two_duplicate_lines_is_not_hidden(tmp_path):
    p = make_files(tmp_path, holdout=[HIT, facts_line("H2", diagnosis="knee")])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    assert not out.exists()


def test_a_nested_fact_is_read_by_the_gate(tmp_path):
    nested = {"extra": {"notes": [["knee", "was warranted"]], "count": 3}}
    p = make_files(tmp_path, holdout=[facts_line("H5", **nested)])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    assert "case_id H5, field extra, term warranted" in out.read_text()


@pytest.mark.parametrize("bad", ["missing", "garbage", "no_case_id"])
def test_bad_input_exits_nonzero_and_writes_no_report(tmp_path, bad):
    p = make_files(tmp_path)
    if bad == "missing":
        p["hold"].unlink()
    elif bad == "garbage":
        p["facts"].write_text("{not json\n")
    else:
        write(p["hold"], [{"status": "ok", "facts": {"diagnosis": "knee"}}])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    assert not out.exists()


def test_a_small_dev_set_and_labels_without_a_year_still_give_a_report(tmp_path):
    p = make_files(tmp_path, n=4)
    write(p["labels"], [{"case_id": f"D{i}", "overturned": i % 2 == 0} for i in range(4)])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) == 0
    assert "- cases: 4" in out.read_text()


@pytest.mark.parametrize("shape", ["flat", "id_on_line"])
def test_a_facts_record_itself_or_one_without_its_own_case_id_is_gated(tmp_path, shape):
    if shape == "flat":
        rows = [{"case_id": "H1", "diagnosis": "knee"}, {"case_id": "H2", "history": ["thus"]}]
    else:
        rows = [{"case_id": "H2", "status": "ok", "facts": {"history": ["thus"]}}]
    p = make_files(tmp_path, holdout=rows)
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    assert "case_id H2, field history, term thus" in out.read_text()


def test_flat_dev_facts_raw_keys_and_text_labels_give_a_report(tmp_path):
    p = make_files(tmp_path, n=6)
    write(p["facts"], [{"case_id": f"D{i}", "diagnosis": "knee"} for i in range(6)])
    write(p["cases"], [{"ReferenceID": f"D{i}", "Findings": "knee"} for i in range(6)])
    labels = [{"case_id": f"D{i}", "Determination": "Overturned Decision"} for i in range(3)]
    labels += [{"case_id": f"D{i}", "Determination": "Upheld Decision"} for i in range(3, 6)]
    write(p["labels"], labels)
    write(p["hold"], [{"case_id": "H1", "diagnosis": "knee"}])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) == 0
    report = out.read_text()
    assert report.count("- cases: 6") == 2
    assert "share of the larger class: 50.0%" in report
    assert "PASSED: zero hits" in report


def test_one_dev_case_still_gives_a_report(tmp_path):
    p = make_files(tmp_path, n=1)
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) == 0
    assert "- accuracy: n/a" in out.read_text()


def test_a_fact_the_schema_does_not_name_is_still_read_by_the_gate(tmp_path):
    odd = {"case_id": "H9", "status": "ok", "facts": {"case_id": "H9", "note": "was reasonable"}}
    p = make_files(tmp_path, holdout=[odd])
    out = tmp_path / "r.md"
    assert lp.main(argv(p, out)) != 0
    assert "case_id H9, field note, term reasonable" in out.read_text()
