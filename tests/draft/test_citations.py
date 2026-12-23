import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from denial_appeals.draft import citations, write
from denial_appeals.draft.citations import UnsourcedClaim

CASE = Path(__file__).parent.parent / "fixtures" / "synthetic_case"
DOCS = {
    "a.txt": "The patient   has\nasthma. Drug Alpha failed.",
    "b.txt": "Only here: Drug Beta caused a rash.",
}


def claim(text="c", doc="a.txt", quote="asthma"):
    return {"text": text, "document_id": doc, "quote": quote}


class FakeClient:
    def __init__(self, data, stop="end_turn"):
        self.calls = []
        self.messages = NS(create=self._create)
        self._reply = NS(
            stop_reason=stop,
            content=[NS(type="text", text=json.dumps(data))],
        )

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._reply


def test_good_claims_pass_with_whitespace_collapsed():
    citations.check(
        [claim(quote="patient has asthma."), claim(doc="b.txt", quote="Drug Beta")], DOCS
    )


@pytest.mark.parametrize(
    "bad",
    [
        claim("NAMEDCLAIM", doc="nope.txt"),
        claim("NAMEDCLAIM", quote=""),
        claim("NAMEDCLAIM", quote="   "),
        claim("", quote="asthma"),
        claim("NAMEDCLAIM", quote="asthma?"),
        claim("NAMEDCLAIM", quote="Asthma"),
        claim("NAMEDCLAIM", quote="Drug Beta caused a rash"),
    ],
)
def test_bad_claim_is_refused_and_named(bad):
    with pytest.raises(UnsourcedClaim) as e:
        citations.check([claim(), bad], DOCS)
    assert repr(bad["text"]) in str(e.value)


def test_draft_text_is_built_only_from_checked_claims(tmp_path):
    out = tmp_path / "draft.md"
    data = {
        "claims": [
            {
                "text": "Drug Alpha was tried and failed.",
                "document_id": "clinical_note.txt",
                "quote": "Drug Alpha was tried for 12 weeks without relief.",
            }
        ],
        "missing_documents": [],
        "extra": "EXTRASENTENCE",
    }
    client = FakeClient(data)
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) == 0
    text = out.read_text()
    expected = write.render(data["claims"])
    assert text == expected
    assert "EXTRASENTENCE" not in text
    assert text.startswith(write.HEADING)
    assert write.NOTICE in text
    assert '[clinical_note.txt] "Drug Alpha was tried for 12 weeks without relief."' in text


def test_one_bad_claim_among_good_leaves_no_draft(tmp_path, capsys):
    out = tmp_path / "draft.md"
    good = {
        "text": "Drug Beta caused a rash.",
        "document_id": "clinical_note.txt",
        "quote": "Drug Beta caused a severe rash",
    }
    bad = dict(good, text="BADCLAIM", quote="a quote nobody wrote")
    client = FakeClient({"claims": [good, bad], "missing_documents": []})
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert len(client.calls) == 1
    assert code != 0
    assert not out.exists()
    assert "BADCLAIM" in capsys.readouterr().err


MALFORMED = [
    "just a string",
    None,
    3,
    {"text": "x", "document_id": ["a"], "quote": "q"},
]


@pytest.mark.parametrize("bad", MALFORMED)
def test_malformed_claim_is_unsourced_not_a_crash(bad):
    with pytest.raises(UnsourcedClaim):
        citations.check([bad], DOCS)


def test_unencodable_text_leaves_no_draft_file(tmp_path, capsys):
    out = tmp_path / "draft.md"
    good = {
        "text": "Drug Beta \ud800 rash.",
        "document_id": "clinical_note.txt",
        "quote": "Drug Beta caused a severe rash",
    }
    client = FakeClient({"claims": [good], "missing_documents": []})
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert code != 0
    assert not out.exists()
    assert "no draft" in capsys.readouterr().err
