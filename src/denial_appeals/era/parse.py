"""Parse an X12 835 (005010X221A1) file into claims. A file that breaks a rule is refused whole."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Context, Decimal, Inexact, Rounded

MAX_BYTES = 20 * 1024 * 1024
ISA_LENGTH = 106
CAS_TRIPLETS = 6
MAX_AMOUNT_CHARS = 30
_EXACT = Context(prec=80, traps=[Inexact, Rounded])  # 30 characters times 100 fit exactly
_AMOUNT = re.compile(r"-?(\d+\.?\d*|\.\d+)")
_LINE_BREAKS = "\r\n"


class EraRefused(ValueError):
    """The file is not a whole, well-formed 835; no claim is given."""


@dataclass(frozen=True)
class Claim:
    payer: str
    payment_date: date | None
    clinic_claim_number: str
    payer_claim_number: str
    member_name: str
    member_id: str
    status: str
    charge_cents: int
    paid_cents: int
    adjustments: tuple[tuple[str, str, int, str], ...]
    remarks: tuple[str, ...]
    # (procedure, charge_cents, paid_cents) of each service line; triage reads it to see which
    # lines went unpaid. Left out of comparison: the adjustments and amounts already say it.
    lines: tuple[tuple[str, int, int], ...] = field(default=(), compare=False)
    # For each adjustment, the index in `lines` of its service line, or -1 for the claim itself.
    # Empty on a hand-built claim: triage then falls back on the procedure.
    adjustment_lines: tuple[int, ...] = field(default=(), compare=False)


def cents(text: str) -> int:
    if not _AMOUNT.fullmatch(text):
        raise EraRefused(f"amount is not a number: {text!r}")
    if len(text) > MAX_AMOUNT_CHARS:
        raise EraRefused("amount is too long")
    value = _EXACT.multiply(Decimal(text), 100)
    if value != value.to_integral_value():
        raise EraRefused(f"amount has more than two decimals: {text!r}")
    return int(value)


def _int(text: str, what: str) -> int:
    if not text.isascii() or not text.isdigit():
        raise EraRefused(f"{what} is not a count: {text!r}")
    return int(text)


def _el(elems: list[str], i: int) -> str:
    return elems[i] if i < len(elems) else ""


def _segments(data: bytes) -> list[tuple[str, list[str]]]:
    """Return the (id, elements) of each segment of the interchange; sub separator last."""
    if len(data) > MAX_BYTES:
        raise EraRefused("file is over 20 MB")
    if not data:
        raise EraRefused("file is empty")
    if not data.startswith(b"ISA"):
        raise EraRefused("file does not start with ISA")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise EraRefused("file is not text") from None
    if len(text) < ISA_LENGTH:
        raise EraRefused("file is cut inside the ISA segment")
    elem, sub, term = text[3], text[104], text[105]
    if len({elem, sub, term}) != 3:
        raise EraRefused("separators are not distinct")
    seps = {elem, sub, term}
    for ch in text:
        if (ord(ch) < 32 or ord(ch) == 127) and ch not in seps and ch not in _LINE_BREAKS:
            raise EraRefused(f"control byte {ord(ch)} in file")
    if any(c in text[: ISA_LENGTH - 1] for c in _LINE_BREAKS if c not in seps):
        raise EraRefused("line break inside the ISA segment")
    isa = text[: ISA_LENGTH - 1].split(elem)
    if len(isa) != 17 or isa[0] != "ISA" or isa[16] != sub:
        raise EraRefused("ISA segment is malformed")
    segs = [("ISA", isa)]
    skip = "".join(c for c in _LINE_BREAKS if c not in seps)
    pieces = text[ISA_LENGTH:].split(term)
    tail = pieces.pop()
    if tail.strip(skip):
        raise EraRefused("file is cut: the last segment has no end")
    for piece in pieces:
        piece = piece.lstrip(skip)
        if not piece:
            raise EraRefused("empty segment")
        if any(c in piece for c in skip):
            raise EraRefused("line break inside a segment")
        elems = piece.split(elem)
        segs.append((elems[0], elems))
    segs.append(("", [sub]))
    return segs


def parse(data: bytes) -> list[Claim]:
    segs = _segments(data)
    sub = segs.pop()[1][0]
    if len(segs) < 2 or segs[-1][0] != "IEA":
        raise EraRefused("file is cut: no IEA")
    isa, iea = segs[0][1], segs[-1][1]
    if _el(iea, 2) != isa[13]:
        raise EraRefused("ISA13 and IEA02 do not agree")
    claims: list[Claim] = []
    group: list[str] | None = None
    st_start = -1
    st: list[str] = []
    body: list[list[str]] = []
    for i, (sid, elems) in enumerate(segs[1:-1], start=1):
        if sid == "GS":
            if group is not None:
                raise EraRefused("GS inside a group")
            group = elems
        elif sid == "GE":
            if group is None or st_start >= 0:
                raise EraRefused("GE out of place")
            if _el(elems, 2) != _el(group, 6):
                raise EraRefused("GS06 and GE02 do not agree")
            group = None
        elif sid == "ST":
            if group is None or st_start >= 0:
                raise EraRefused("ST out of place")
            if _el(elems, 1) != "835":
                raise EraRefused("transaction set is not 835")
            st_start, st, body = i, elems, []
        elif sid == "SE":
            if st_start < 0:
                raise EraRefused("SE without ST")
            if _int(_el(elems, 1), "SE01") != i - st_start + 1:
                raise EraRefused("SE01 does not count the segments")
            if _el(elems, 2) != _el(st, 2):
                raise EraRefused("ST02 and SE02 do not agree")
            claims.extend(_set_claims(body, sub))
            st_start = -1
        elif sid in ("ISA", "IEA"):
            raise EraRefused(f"{sid} out of place")
        elif st_start >= 0:
            body.append(elems)
        else:
            raise EraRefused(f"segment {sid} outside a transaction set")
    if group is not None or st_start >= 0:
        raise EraRefused("file is cut: a group or set is not closed")
    return claims


def _name(elems: list[str]) -> str:
    last, first = _el(elems, 3), _el(elems, 4)
    return f"{last}, {first}" if first else last


def _set_claims(body: list[list[str]], sub: str) -> list[Claim]:
    payer = ""
    pay_date: date | None = None
    raw: list[dict] = []
    for elems in body:
        sid = elems[0]
        cur = raw[-1] if raw else None
        if sid == "BPR":
            text = _el(elems, 16)
            if text:
                try:
                    pay_date = datetime.strptime(text, "%Y%m%d").date()
                except ValueError:
                    raise EraRefused(f"BPR16 is not a date: {text!r}") from None
        elif sid == "N1" and _el(elems, 1) == "PR":
            payer = _el(elems, 2)
        elif sid == "CLP":
            if len(elems) < 5:
                raise EraRefused("CLP is too short")
            raw.append(
                {
                    "clinic": _el(elems, 1),
                    "status": _el(elems, 2),
                    "charge": cents(_el(elems, 3)),
                    "paid": cents(_el(elems, 4) or "0"),
                    "payer_no": _el(elems, 7),
                    "name": "",
                    "qc": "",
                    "il": "",
                    "adj": [],
                    "adj_line": [],
                    "remarks": [],
                    "lines": [],
                    "proc": "",
                }
            )
        elif sid == "NM1" and cur is not None:
            who = _el(elems, 1)
            mid = _el(elems, 9) if _el(elems, 8) == "MI" else ""
            if who == "QC":
                cur["name"], cur["qc"] = _name(elems), mid
            elif who == "IL":
                cur["il"] = mid
        elif sid == "SVC":
            if cur is None:
                raise EraRefused("SVC before any CLP")
            proc = _el(elems, 1).replace(sub, ":")
            cur["proc"] = proc
            cur["lines"].append((proc, cents(_el(elems, 2)), cents(_el(elems, 3) or "0")))
        elif sid == "CAS" and cur is not None:
            group = _el(elems, 1)
            for k in range(CAS_TRIPLETS):
                reason, amount = _el(elems, 2 + 3 * k), _el(elems, 3 + 3 * k)
                if not reason and not amount:
                    continue
                if not reason:
                    raise EraRefused("CAS amount without a reason code")
                cur["adj"].append((group, reason, cents(amount), cur["proc"]))
                cur["adj_line"].append(len(cur["lines"]) - 1)
        elif sid == "LQ" and cur is not None and _el(elems, 1) == "HE" and _el(elems, 2):
            cur["remarks"].append(_el(elems, 2))
    return [
        Claim(
            payer=payer,
            payment_date=pay_date,
            clinic_claim_number=r["clinic"],
            payer_claim_number=r["payer_no"],
            member_name=r["name"],
            member_id=r["qc"] or r["il"],
            status=r["status"],
            charge_cents=r["charge"],
            paid_cents=r["paid"],
            adjustments=tuple(r["adj"]),
            remarks=tuple(r["remarks"]),
            lines=tuple(r["lines"]),
            adjustment_lines=tuple(r["adj_line"]),
        )
        for r in raw
    ]
