"""The facts a case keeps, and the check that each one is copied from the cut text."""

import re
from dataclasses import asdict, dataclass, fields

from denial_appeals.facts.leaks import find_leaks

NOT_VERBATIM = "not_verbatim"
LEAK = "leak"
EMPTY = "empty"


class UnknownKey(ValueError):
    """`Facts.from_dict` was given a key the record does not have."""


@dataclass(frozen=True)
class Facts:
    case_id: str
    age_range: str
    requested_service: str | None = None
    diagnosis: str | None = None
    history: tuple[str, ...] = ()
    prior_treatments: tuple[str, ...] = ()
    plan_denial_reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("history", "prior_treatments"):
            value = getattr(self, name)
            if value is None:
                value = ()
            elif isinstance(value, str):
                value = (value,)
            object.__setattr__(self, name, tuple(value))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["history"] = list(self.history)
        d["prior_treatments"] = list(self.prior_treatments)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "Facts":
        names = {f.name for f in fields(cls)}
        unknown = set(data) - names
        if unknown:
            raise UnknownKey(f"unknown keys: {sorted(unknown)}")
        return cls(**data)


@dataclass(frozen=True)
class Dropped:
    field: str
    span: str
    reason: str


_SINGLE = ("requested_service", "diagnosis", "plan_denial_reason")
_LISTS = ("history", "prior_treatments")


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _leaks(norm: str, cut_norm: str) -> bool:
    """The span leaks, or the whole words it was cut from do.

    A span cut mid-word ("herefore") could hide a lexicon term from the word-start
    match, so each place it stands in the cut text is widened to whole words first.
    """
    if find_leaks(norm):
        return True
    for m in re.finditer(re.escape(norm), cut_norm):
        start, end = m.start(), m.end()
        while start > 0 and re.match(r"\w", cut_norm[start - 1]) and re.match(r"\w", norm[0]):
            start -= 1
        while end < len(cut_norm) and re.match(r"\w", cut_norm[end]) and re.match(r"\w", norm[-1]):
            end += 1
        if find_leaks(cut_norm[start:end]):
            return True
    return False


def _judge(span: object, cut_norm: str) -> tuple[str | None, str | None]:
    """Return (kept span, None) or (None, reason)."""
    if not isinstance(span, str):
        return None, NOT_VERBATIM
    norm = _collapse(span)
    if not norm:
        return None, EMPTY
    if norm not in cut_norm:
        return None, NOT_VERBATIM
    if _leaks(norm, cut_norm):
        return None, LEAK
    return norm, None


def _shown(span: object) -> str:
    return span if isinstance(span, str) else repr(span)


def check_facts(
    case_id: str, age_range: str, proposed: dict, cut_text: str
) -> tuple[Facts, list[Dropped]]:
    """Keep each proposed span only if it is verbatim in the cut text and leaks nothing."""
    cut_norm = _collapse(cut_text)
    dropped: list[Dropped] = []
    single: dict[str, str | None] = {}
    for name in _SINGLE:
        value = proposed.get(name)
        if value is None:
            single[name] = None
            continue
        kept, reason = _judge(value, cut_norm)
        if reason is not None:
            dropped.append(Dropped(name, _shown(value), reason))
        single[name] = kept
    multi: dict[str, tuple[str, ...]] = {}
    for name in _LISTS:
        value = proposed.get(name)
        if isinstance(value, str):
            value = [value]
        elif not isinstance(value, (list, tuple)):
            if value is not None:
                dropped.append(Dropped(name, _shown(value), NOT_VERBATIM))
            value = []
        kept_list: list[str] = []
        for span in value:
            kept, reason = _judge(span, cut_norm)
            if reason is not None:
                dropped.append(Dropped(name, _shown(span), reason))
            elif kept is not None and kept not in kept_list:
                kept_list.append(kept)
        multi[name] = tuple(kept_list)
    facts = Facts(
        case_id=case_id,
        age_range=age_range,
        requested_service=single["requested_service"],
        diagnosis=single["diagnosis"],
        history=multi["history"],
        prior_treatments=multi["prior_treatments"],
        plan_denial_reason=single["plan_denial_reason"],
    )
    return facts, dropped
