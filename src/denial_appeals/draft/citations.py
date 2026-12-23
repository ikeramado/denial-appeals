"""Check that every claim of a draft quotes a document it was given."""

import re

PROMISES = (
    "will be approved",
    "will be overturned",
    "guarantee",
    "certain to",
    "we are confident",
)


class UnsourcedClaim(ValueError):
    """A claim the code cannot match to a quote of a given document."""


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def check(claims: list[dict], documents: dict[str, str]) -> None:
    """Raise UnsourcedClaim, naming the claim, for the first claim that fails."""
    collapsed = {name: _collapse(text) for name, text in documents.items()}
    for claim in claims:
        if not isinstance(claim, dict):
            raise UnsourcedClaim(f"claim is not an object: {claim!r}")
        text = claim.get("text")
        doc_id = claim.get("document_id")
        quote = claim.get("quote")
        label = repr(text)
        if not isinstance(doc_id, str):
            raise UnsourcedClaim(f"document_id is not a string for claim {label}")
        if not isinstance(text, str) or not _collapse(text):
            raise UnsourcedClaim(f"empty claim: {label}")
        if not isinstance(quote, str) or not _collapse(quote):
            raise UnsourcedClaim(f"empty quote for claim {label}")
        if doc_id not in collapsed:
            raise UnsourcedClaim(f"unknown document {doc_id!r} for claim {label}")
        if _collapse(quote) not in collapsed[doc_id]:
            raise UnsourcedClaim(f"quote not found in {doc_id} for claim {label}")
        # The draft copies both the text and the quote, so neither may hold a promise.
        for part, value in (("claim", text), ("quote of claim", quote)):
            lowered = _collapse(value).lower()
            for phrase in PROMISES:
                if phrase in lowered:
                    raise UnsourcedClaim(f"promise of outcome ({phrase!r}) in {part} {label}")
