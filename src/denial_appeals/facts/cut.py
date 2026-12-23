"""Cut the findings text before the result."""

import re

_MARKER = re.compile(r"final\s*result\s*:", re.IGNORECASE)


class MissingMarker(ValueError):
    """The text has no `Final Result:` marker."""


def cut(findings: str) -> str:
    """Return the text before the first marker; raise MissingMarker when there is none.

    The whitespace just before the marker belongs to it, so "A. Final Result: B" and
    "A.Final Result: B" both cut to "A.".
    """
    match = _MARKER.search(findings)
    if match is None:
        raise MissingMarker("no 'Final Result:' marker in the text")
    return findings[: match.start()].rstrip()
