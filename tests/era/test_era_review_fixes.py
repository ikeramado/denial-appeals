import dataclasses

import pytest

from denial_appeals.era import parse
from denial_appeals.era.parse import Claim, EraRefused
from denial_appeals.era.triage import triage


def isa(ctrl="000000905"):
    parts = [
        "ISA", "00", " " * 10, "00", " " * 10, "ZZ", "PAYER".ljust(15), "ZZ", "CLINIC".ljust(15),
        "261201", "1253", "^", "00501", ctrl, "0", "T", ":",
    ]  # fmt: skip
    return "*".join(parts) + "~"


def build(body):
    segs = ["ST*835*0001", *body]
    segs.append(f"SE*{len(segs) + 1}*0001")
    out = [isa(), "GS*HP*PAYER*CLINIC*20261201*1253*77*X*005010X221A1~"]
    out.extend(s + "~" for s in segs)
    out.extend(["GE*1*77~", "IEA*1*000000905~"])
    return "".join(out).encode()


BODY = [
    "N1*PR*P",
    "CLP*C1*1*100.00*50.00*0*12*X",
    "SVC*HC:A*50.00*50.00",
    "CAS*CO*16*9.00",
    "SVC*HC:A*50.00*0",
    "CAS*CO*96*5.00",
]


def test_adjustments_are_tied_to_their_own_service_line():
    claim = parse.parse(build(BODY))[0]
    assert claim.adjustment_lines == (0, 1)
    d = triage(claim)
    assert (d.reason_code, d.denied_cents) == ("96", 500)


def test_same_procedure_on_two_lines_counts_only_the_unpaid_line():
    lines = (("HC:A", 5000, 5000), ("HC:A", 5000, 0))
    adj = (("CO", "16", 900, "HC:A"), ("CO", "96", 500, "HC:A"))
    c = Claim(
        payer="P", payment_date=None, clinic_claim_number="C", payer_claim_number="P",
        member_name="", member_id="", status="1", charge_cents=10000, paid_cents=5000,
        adjustments=adj, remarks=(), lines=lines, adjustment_lines=(0, 1),
    )  # fmt: skip
    assert dataclasses.is_dataclass(c)
    d = triage(c)
    assert (d.reason_code, d.denied_cents) == ("96", 500)


def test_line_break_inside_the_isa_segment_refuses_the_file():
    good = build(BODY)
    assert parse.parse(good)
    bad = good.replace(b"PAYER      ", b"PAYE\n      ", 1)
    assert len(bad) == len(good)
    assert bad != good
    with pytest.raises(EraRefused):
        parse.parse(bad)


def test_amount_too_long_is_refused_not_rounded():
    for text in ["1" * 40 + ".00", "1" * 28 + ".00"]:
        with pytest.raises(EraRefused):
            parse.cents(text)
    assert parse.cents("1" * 20 + ".05") == int("1" * 20 + "05")
