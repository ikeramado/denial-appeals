import html
import json

from denial_appeals.draft.letter import LetterFields, render_letter
from denial_appeals.web import margin
from tests.web.test_queue import fake, letter_case

TEXTS = {
    "denial.txt": "Notice\nDrug Zeta is not covered.\nCall us.",
    "ehr_note_2026-06-01_1.txt": "Visit\n\nDrug Alpha was tried\nfor 12 weeks.\nNext visit in May.",
}
CLAIMS = [
    {
        "text": "Drug Alpha did not help.",
        "document_id": "ehr_note_2026-06-01_1.txt",
        "quote": "Drug Alpha was tried for 12 weeks",
    },
    {"text": "The plan said no.", "document_id": "denial.txt", "quote": "Drug Zeta is not covered"},
]
LETTER = render_letter(
    CLAIMS,
    LetterFields(
        date="2026-07-01",
        plan_name="Plan A",
        member_name="Pat Example",
        claim_number="C-1",
        service="Drug Zeta",
        sender_name="Dr Lee",
        sender_role="Physician",
        clinic_name="Main Clinic",
    ),
)


def said(letter, claims=CLAIMS):
    return [b for b in margin.blocks(letter, TEXTS, claims, "denial.txt") if b.status]


def test_each_sentence_has_the_passage_it_quotes_and_the_fixed_lines_have_none():
    alpha, plan = said(LETTER)
    assert (alpha.status, plan.status) == (margin.SUPPORTED, margin.SUPPORTED)
    assert alpha.text == "Drug Alpha did not help."
    assert alpha.title == "Visit note, June 1, 2026"
    assert alpha.line == ("", "Drug Alpha was tried\nfor 12 weeks", ".")
    assert alpha.before == ["Visit"] and alpha.after == ["Next visit in May."]
    assert plan.title == "The plan's denial letter"
    assert plan.before == ["Notice"] and plan.after == ["Call us."]


def test_a_quote_that_is_not_in_the_document_is_never_shown_as_support():
    false = LETTER.replace("Drug Zeta is not covered", "Drug Zeta is covered")
    assert [b.status for b in said(false)] == [margin.SUPPORTED, margin.NOT_FOUND]
    other = LETTER.replace("Source: denial.txt", "Source: another.txt")
    assert [b.status for b in said(other)] == [margin.SUPPORTED, margin.NOT_FOUND]


def test_an_edited_sentence_and_one_with_no_source_are_named():
    edited = LETTER.replace("did not help", "made it worse")
    assert [b.status for b in said(edited)] == [margin.CHANGED, margin.SUPPORTED]
    # A letter of an earlier version kept no claims: nothing says who wrote the sentence.
    assert [b.status for b in said(edited, None)] == [margin.SUPPORTED, margin.SUPPORTED]
    added = LETTER.replace("Drug Alpha did not", "Drug Zeta always works.\n\nDrug Alpha did not")
    found = said(added)
    assert [b.status for b in found] == [margin.NO_SOURCE, margin.SUPPORTED, margin.SUPPORTED]
    assert found[0].text == "Drug Zeta always works."


def test_the_page_marks_what_a_person_changed_by_hand(tmp_path):
    http, case_id, _ = letter_case(tmp_path)
    kept = json.loads((tmp_path / "cases" / case_id / "letter.json").read_text())
    assert [c["text"] for c in kept["claims"]] == ["Drug Alpha did not help."]
    page = html.unescape(http.get(f"/cases/{case_id}").text)
    assert f"<mark>{fake.NOTE}</mark>" in page
    assert "Every statement quotes" in page and "Edited by hand" not in page
    letter = (tmp_path / "cases" / case_id / "letter.txt").read_text()
    changed = letter.replace("did not help", "<b>cured</b> nobody")
    shown = http.post(f"/cases/{case_id}/letter/edit", data={"text": changed}).text
    assert "Edited by hand." in shown and "1 of 1 statements need a look" in shown
    assert "<b>cured</b>" not in shown
