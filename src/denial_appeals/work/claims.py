"""Whether two records can be one member of one payer, so that joining never mixes two people."""

import re

from denial_appeals.queue.db import last_name


def _given(member_name: str) -> list[str]:
    """The words of a name that are not its last name, without case."""
    text = (member_name or "").strip()
    if "," in text:
        words = text.split(",", 1)[1].split()
    else:
        words = text.split()[:-1]
    return [w.casefold().strip(".") for w in words if w.strip(".")]


def same_member(first: str, second: str) -> bool:
    """Same last name and a first given name that agrees; a name with none cannot be told."""
    if not last_name(first) or last_name(first) != last_name(second):
        return False
    a, b = _given(first), _given(second)
    if not a or not b:
        return False
    short, long = sorted((a[0], b[0]), key=len)
    return long == short or (len(short) == 1 and long.startswith(short))


def same_payer(first: str, second: str) -> bool:
    """The first word of the two payer names agrees, without case; an empty name cannot be told."""
    words = [re.findall(r"[a-z0-9]+", (p or "").casefold()) for p in (first, second)]
    return bool(words[0]) and bool(words[1]) and words[0][0] == words[1][0]
