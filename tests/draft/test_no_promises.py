import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from denial_appeals.draft import citations, write
from denial_appeals.draft.citations import UnsourcedClaim

CASE = Path(__file__).parent.parent / "fixtures" / "synthetic_case"
DOCS = {"a.txt": "Drug Alpha failed."}
REQUIRED_PHRASES = [
    "will be approved",
    "will be overturned",
    "guarantee",
    "certain to",
    "we are confident",
]


class FakeClient:
    def __init__(self, data):
        self.messages = NS(create=self._create)
        self._reply = NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(data))])

    def _create(self, **kwargs):
        return self._reply


def test_fixed_list_holds_the_required_phrases():
    assert set(REQUIRED_PHRASES) <= set(citations.PROMISES)


@pytest.mark.parametrize("phrase", REQUIRED_PHRASES)
@pytest.mark.parametrize("shape", [str, str.upper, str.title])
def test_promise_is_refused_in_any_case(phrase, shape):
    claim = {
        "text": f"This appeal {shape(phrase)} by the plan.",
        "document_id": "a.txt",
        "quote": "Drug Alpha failed.",
    }
    with pytest.raises(UnsourcedClaim):
        citations.check([claim], DOCS)


def test_promise_leaves_no_draft(tmp_path):
    out = tmp_path / "draft.md"
    claim = {
        "text": "The appeal will be approved.",
        "document_id": "clinical_note.txt",
        "quote": "Drug Alpha was tried for 12 weeks without relief.",
    }
    client = FakeClient({"claims": [claim], "missing_documents": []})
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) != 0
    assert not out.exists()


def test_every_draft_holds_the_notice(tmp_path):
    out = tmp_path / "draft.md"
    claim = {
        "text": "Drug Alpha failed.",
        "document_id": "clinical_note.txt",
        "quote": "Drug Alpha was tried for 12 weeks without relief.",
    }
    client = FakeClient({"claims": [claim], "missing_documents": []})
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) == 0
    text = out.read_text()
    assert "needs a professional's review" in text
    assert "not medical advice" in text


@pytest.mark.parametrize("phrase", REQUIRED_PHRASES)
@pytest.mark.parametrize("gap", ["  ", "\n", "\t", " \n "])
def test_promise_split_by_other_whitespace_is_refused(phrase, gap):
    words = phrase.split(" ")
    if len(words) == 1:
        words = [phrase, "of payment"]
    claim = {
        "text": f"This appeal {gap.join(words)} by the plan.",
        "document_id": "a.txt",
        "quote": "Drug Alpha failed.",
    }
    with pytest.raises(UnsourcedClaim):
        citations.check([claim], DOCS)


@pytest.mark.parametrize("phrase", REQUIRED_PHRASES)
def test_promise_in_a_quote_is_refused(phrase):
    docs = {"a.txt": f"Drug Alpha failed. The clinic {phrase.upper()} payment."}
    claim = {
        "text": "Drug Alpha failed.",
        "document_id": "a.txt",
        "quote": f"The clinic {phrase.upper()} payment.",
    }
    with pytest.raises(UnsourcedClaim) as e:
        citations.check([claim], docs)
    assert "quote" in str(e.value)


def test_promise_in_a_quote_leaves_no_draft(tmp_path, capsys):
    case = tmp_path / "case"
    case.mkdir()
    (case / "denial_letter.txt").write_text("The plan denied Drug Alpha.\n")
    (case / "promo.txt").write_text("We are confident\nthe denial will be overturned.\n")
    out = tmp_path / "draft.md"
    claim = {
        "text": "The plan denied Drug Alpha.",
        "document_id": "promo.txt",
        "quote": "We are confident the denial will be overturned.",
    }
    client = FakeClient({"claims": [claim], "missing_documents": []})
    assert write.main(["--case", str(case), "--out", str(out)], client=client) not in (0, 3)
    assert not out.exists()
    assert "promise of outcome" in capsys.readouterr().err
