"""Turn checked claims into a letter: fixed lines, typed fields and the claims, nothing else."""

import re
import unicodedata
from dataclasses import dataclass
from dataclasses import fields as _fields

from denial_appeals.draft.write import NOTICE

SALUTATION = "Dear Appeals Reviewer,"
REQUEST = "Please review the enclosed documents and reconsider this decision."
CLOSING = "Sincerely,"


class LetterRefused(ValueError):
    """The letter cannot be written: no claim, or a field that is empty or not one plain line."""


@dataclass(frozen=True)
class LetterFields:
    date: str
    plan_name: str
    member_name: str
    claim_number: str
    service: str
    sender_name: str
    sender_role: str
    clinic_name: str


def _line(label: str, value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LetterRefused(f"{label} is empty")
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise LetterRefused(f"{label} holds a newline or a control character")
    return value


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _paragraph(claim) -> str:
    if not isinstance(claim, dict):
        raise LetterRefused(f"claim is not an object: {claim!r}")
    text, doc, quote = (claim.get(k) for k in ("text", "document_id", "quote"))
    for label, value in (("text", text), ("document_id", doc), ("quote", quote)):
        if not isinstance(value, str) or not _one_line(value):
            raise LetterRefused(f"claim {label} is empty")
    return f'{_one_line(text)} (Source: {_one_line(doc)}, "{_one_line(quote)}")'


def render_letter(claims: list[dict], fields: LetterFields) -> str:
    """The letter's text; raise LetterRefused for no claim or a bad field."""
    if not claims:
        raise LetterRefused("no claim: the letter would hold nothing to ask")
    f = {x.name: _line(x.name, getattr(fields, x.name)) for x in _fields(LetterFields)}
    paragraphs = [_paragraph(c) for c in claims]
    service, member = f["service"], f["member_name"]
    opening = f"I am writing to ask you to reconsider the denial of {service} for {member}."
    lines = [
        f["date"],
        "",
        f"To: {f['plan_name']} Appeals Department",
        "",
        f"Re: Appeal of the denial of {f['service']}",
        f"Member: {f['member_name']}",
        f"Claim or reference number: {f['claim_number']}",
        "",
        SALUTATION,
        "",
        opening,
        "",
    ]
    for p in paragraphs:
        lines += [p, ""]
    lines += [
        REQUEST,
        "",
        CLOSING,
        f["sender_name"],
        f["sender_role"],
        f["clinic_name"],
        "",
        NOTICE,
    ]
    return "\n".join(lines) + "\n"
