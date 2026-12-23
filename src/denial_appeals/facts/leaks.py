"""Terms that carry the reviewer's reasoning."""

import re

LEXICON: tuple[str, ...] = (
    "medically necessary",
    "medical necessity",
    "medically indicated",
    "medically appropriate",
    "necessary",
    "necessity",
    "indicated",
    "appropriate",
    "inappropriate",
    "warranted",
    "justified",
    "reasonable",
    "therefore",
    "thus",
    "reviewer",
    "determined",
    "overturn",
    "overturned",
    "uphold",
    "upheld",
    "standard of care",
    "support the",
    "support use",
    "support this",
    "not support",
    "supports",
    "supported",
    "recommend",
    "should",
    "not meet",
    "meet the criteria",
    "meet the requirements",
    "meet criteria",
    "meet these",
    "meet this",
    "meets",
    "efficacy",
    "superior to",
    "literature",
    "guideline",
    "not met",
    "met the criteria",
    "met the requirements",
    "in summary",
    "in conclusion",
    "shown to",
    "researchers",
    "research has",
    "research shows",
    "research demonstrates",
    "research suggests",
    "clinical trials found",
    "clinical trials show",
    "clinical trials demonstrate",
    "lack of documentation",
    "insufficient evidence",
    "investigational",
    "experimental",
)

_FUNCTION_WORDS = {"the", "this", "these"}


def _pattern(term: str) -> re.Pattern:
    words = term.split()
    end = r"\b" if words[-1] in _FUNCTION_WORDS else ""
    return re.compile(r"\b" + r"[\s-]+".join(map(re.escape, words)) + end, re.IGNORECASE)


_PATTERNS = tuple((term, _pattern(term)) for term in LEXICON)


def find_leaks(text: str) -> list[str]:
    """Return the lexicon terms found in the text, any case, at word starts."""
    return [term for term, pattern in _PATTERNS if pattern.search(text)]
