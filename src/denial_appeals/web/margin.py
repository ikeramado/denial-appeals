"""Set the letter beside its evidence: each paragraph with the passage of the document it cites.

Everything shown is read from the saved letter and the case's documents. A citation is only shown
as support when its quote is really in the document; otherwise the paragraph says what is wrong.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from denial_appeals.draft.letter import REQUEST, SALUTATION

CITED = re.compile(r'(?P<text>.*?)\(Source: (?P<doc>[^"]+), "(?P<quote>.*)"\)\s*', re.DOTALL)
OPENING = "I am writing to ask you to reconsider the denial of "
SUPPORTED, CHANGED, NOT_FOUND, NO_SOURCE = "supported", "changed", "not_found", "no_source"
NEAR_LINES = 1  # lines of the document shown before and after the one quoted


@dataclass(frozen=True)
class Block:
    text: str
    cite: str = ""  # the citation as the letter has it
    status: str | None = None  # None for the letter's fixed lines
    title: str = ""
    before: list[str] = field(default_factory=list)
    line: tuple[str, str, str] = ("", "", "")  # the quoted line: before, the quote, after
    after: list[str] = field(default_factory=list)


def long_date(value) -> str:
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return value
    return f"{value:%B} {value.day}, {value.year}"


def title(name: str, denial: str | None = None) -> str:
    """What a person calls the document; its own file name when nothing better is known."""
    if name == denial:
        return "The plan's denial letter"
    note = re.fullmatch(r"ehr_note_(\d{4}-\d\d-\d\d)_\d+\.txt", name)
    if note:
        return f"Visit note, {long_date(note[1])}"
    return {"ehr_conditions.txt": "Condition list", "ehr_medications.txt": "Medication list"}.get(
        name, name
    )


def _passage(quote: str, text: str):
    words = quote.split()
    found = re.search(r"\s+".join(map(re.escape, words)), text) if words else None
    if found is None:
        return None
    start = text.rfind("\n", 0, found.start()) + 1
    end = text.find("\n", found.end())
    end = len(text) if end < 0 else end
    before = [x for x in text[:start].splitlines() if x.strip()][-NEAR_LINES:]
    after = [x for x in text[end:].splitlines() if x.strip()][:NEAR_LINES]
    return before, (text[start : found.start()], found[0], text[found.end() : end]), after


def blocks(letter: str, texts: dict[str, str], claims=None, denial: str | None = None):
    """The letter's paragraphs in order. `claims` are those the agent wrote, when they were kept."""
    parts = [p.strip("\n") for p in re.split(r"\n\s*\n", letter.replace("\r\n", "\n"))]
    parts = [p for p in parts if p.strip()]
    first = parts.index(SALUTATION) + 1 if SALUTATION in parts else 0
    last = parts.index(REQUEST) if REQUEST in parts else len(parts)
    written = None
    if isinstance(claims, list):
        written = {" ".join(str(c.get("text", "")).split()) for c in claims if isinstance(c, dict)}
    out = []
    for i, part in enumerate(parts):
        cited = CITED.fullmatch(part) if part.rstrip().endswith('")') else None
        if cited is None:
            body = first <= i < last and not part.startswith(OPENING)
            out.append(Block(part, status=NO_SOURCE if body else None))
            continue
        name, text = cited["doc"].strip(), cited["text"].rstrip()
        cite = part[len(text) :].strip()
        passage = _passage(cited["quote"], texts.get(name, ""))
        if passage is None:
            out.append(Block(text, cite, NOT_FOUND, title(name, denial)))
            continue
        changed = written is not None and " ".join(text.split()) not in written
        out.append(
            Block(text, cite, CHANGED if changed else SUPPORTED, title(name, denial), *passage)
        )
    return out
