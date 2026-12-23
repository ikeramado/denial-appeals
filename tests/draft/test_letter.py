import json
from dataclasses import fields, replace
from types import SimpleNamespace as NS

import pytest

from denial_appeals.draft import citations, letter, write

# The words tests/draft/test_no_promises.py forbids, repeated here: tests are not a package.
REQUIRED_PHRASES = [
    "will be approved",
    "will be overturned",
    "guarantee",
    "certain to",
    "we are confident",
]
DOCS = {"a.txt": "Drug Alpha was tried for 12 weeks without relief."}
CLAIMS = [
    {"text": "Drug Alpha failed.", "document_id": "a.txt", "quote": "tried for 12 weeks"},
    {"text": "There was no relief.", "document_id": "a.txt", "quote": "without relief"},
]
FIELDS = letter.LetterFields(
    date="2026-12-22",
    plan_name="Acme Health",
    member_name="Pat Doe",
    claim_number="CL-123",
    service="Drug Alpha",
    sender_name="Sam Roe",
    sender_role="Case worker",
    clinic_name="Free Clinic",
)


class Client:
    def __init__(self, data=None, stop="end_turn", text=None):
        self.requests = []
        body = text if text is not None else json.dumps(data)
        self.reply = NS(stop_reason=stop, content=[NS(type="text", text=body)])
        self.messages = NS(create=self._create)

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        return self.reply


def _data(claims=CLAIMS, missing=(), recommended=()):
    return {
        "claims": list(claims),
        "missing_documents": list(missing),
        "recommended_documents": list(recommended),
    }


def test_draft_returns_checked_claims_and_document_pairs():
    client = Client(
        _data(
            missing=[],
            recommended=[{"document": "lab.txt", "needed_for": "the dose"}],
        )
    )
    got = write.draft(client, DOCS)
    assert got.claims == CLAIMS
    assert got.missing == []
    assert got.recommended == [("lab.txt", "the dose")]
    assert client.requests == [write.build_request(DOCS)]
    claims, missing, recommended = got
    assert (claims, missing, recommended) == (CLAIMS, [], [("lab.txt", "the dose")])


def test_draft_returns_missing_pairs():
    client = Client(_data(claims=[], missing=[{"document": "x.txt", "needed_for": "why"}]))
    got = write.draft(client, DOCS)
    assert got.missing == [("x.txt", "why")]
    assert got.claims == []


def test_draft_returns_checked_claims_beside_missing_documents():
    missing = [{"document": "x.txt", "needed_for": "why"}]
    recommended = [{"document": "lab.txt", "needed_for": "the dose"}]
    client = Client(_data(missing=missing, recommended=recommended))
    got = write.draft(client, DOCS)
    assert got.claims == CLAIMS
    assert got.missing == [("x.txt", "why")]
    assert got.recommended == [("lab.txt", "the dose")]
    assert client.requests == [write.build_request(DOCS)]


def test_draft_with_a_missing_document_drops_claims_that_fail_the_check():
    bad = [{"text": "x", "document_id": "a.txt", "quote": "not in the document"}]
    client = Client(_data(claims=bad, missing=[{"document": "x.txt", "needed_for": "why"}]))
    got = write.draft(client, DOCS)
    assert len(client.requests) == 1
    assert got.claims == []
    assert got.missing == [("x.txt", "why")]


@pytest.mark.parametrize(
    "client",
    [
        Client(text="not json"),
        Client(_data(), stop="max_tokens"),
        Client(_data(claims=[])),
    ],
)
def test_draft_fails_on_a_bad_reply(client):
    with pytest.raises(write.DraftFailed):
        write.draft(client, DOCS)


def test_draft_raises_unsourced_claim():
    bad = [{"text": "x", "document_id": "a.txt", "quote": "not in the document"}]
    with pytest.raises(citations.UnsourcedClaim):
        write.draft(Client(_data(claims=bad)), DOCS)


def test_main_uses_draft(tmp_path, monkeypatch):
    calls = []

    def fake(client, documents):
        calls.append(documents)
        return write.Drafted(CLAIMS, [], [])

    monkeypatch.setattr(write, "draft", fake)
    case = tmp_path / "case"
    case.mkdir()
    (case / "denial_letter.txt").write_text("denied")
    out = tmp_path / "out.md"
    assert write.main(["--case", str(case), "--out", str(out)], client=object()) == 0
    assert calls == [{"denial_letter.txt": "denied"}]
    assert "Drug Alpha failed." in out.read_text()


def test_letter_in_order():
    n = FIELDS
    expected = [
        n.date,
        "",
        "To: Acme Health Appeals Department",
        "",
        "Re: Appeal of the denial of Drug Alpha",
        "Member: Pat Doe",
        "Claim or reference number: CL-123",
        "",
        "Dear Appeals Reviewer,",
        "",
        "I am writing to ask you to reconsider the denial of Drug Alpha for Pat Doe.",
        "",
        'Drug Alpha failed. (Source: a.txt, "tried for 12 weeks")',
        "",
        'There was no relief. (Source: a.txt, "without relief")',
        "",
        "Please review the enclosed documents and reconsider this decision.",
        "",
        "Sincerely,",
        "Sam Roe",
        "Case worker",
        "Free Clinic",
        "",
        write.NOTICE,
    ]
    assert letter.render_letter(CLAIMS, FIELDS) == "\n".join(expected) + "\n"


def test_letter_takes_the_fields_by_keyword():
    assert letter.render_letter(CLAIMS, fields=FIELDS) == letter.render_letter(CLAIMS, FIELDS)


def test_letter_refuses_no_claim():
    with pytest.raises(letter.LetterRefused):
        letter.render_letter([], FIELDS)


@pytest.mark.parametrize("name", [f.name for f in fields(letter.LetterFields)])
@pytest.mark.parametrize("bad", ["", "  ", "a\nb", "a\rb", "a\x00b", "a\x1bb", "a\tb"])
def test_letter_refuses_a_bad_field(name, bad):
    with pytest.raises(letter.LetterRefused):
        letter.render_letter(CLAIMS, replace(FIELDS, **{name: bad}))


def test_every_line_is_fixed_a_field_or_a_claim():
    claims = CLAIMS + [
        {"text": "Third\nclaim.", "document_id": "a.txt", "quote": "tried\nfor 12 weeks"}
    ]
    recommended = "lab.txt would help with the dose"
    text = letter.render_letter(claims, FIELDS)
    allowed = {"", letter.SALUTATION, letter.REQUEST, letter.CLOSING, write.NOTICE}
    allowed |= {getattr(FIELDS, f.name) for f in fields(letter.LetterFields)}
    allowed |= {
        "To: Acme Health Appeals Department",
        "Re: Appeal of the denial of Drug Alpha",
        "Member: Pat Doe",
        "Claim or reference number: CL-123",
        "I am writing to ask you to reconsider the denial of Drug Alpha for Pat Doe.",
    }
    allowed |= {f'{c["text"]} (Source: {c["document_id"]}, "{c["quote"]}")' for c in CLAIMS}
    allowed.add('Third claim. (Source: a.txt, "tried for 12 weeks")')
    lines = text.splitlines()
    assert len(lines) > 20
    assert [x for x in lines if x not in allowed] == []
    assert "lab.txt" not in text and recommended not in text


def test_recommended_documents_never_enter_the_letter():
    got = write.draft(
        Client(_data(recommended=[{"document": "lab.txt", "needed_for": "the dose"}])), DOCS
    )
    text = letter.render_letter(got.claims, FIELDS)
    assert "lab.txt" not in text and "the dose" not in text


def test_fixed_lines_hold_no_forbidden_word():
    blank = letter.LetterFields(**{f.name: "x" for f in fields(letter.LetterFields)})
    claim = [{"text": "x", "document_id": "x", "quote": "x"}]
    text = " ".join(letter.render_letter(claim, blank).lower().split())
    assert "Please review" in letter.render_letter(claim, blank)
    for phrase in REQUIRED_PHRASES + list(citations.PROMISES):
        assert phrase not in text
