from datetime import date

import pytest

from denial_appeals.era import parse
from denial_appeals.era.parse import Claim, EraRefused


def isa(e="*", s=":", t="~", ctrl="000000905"):
    parts = [
        "ISA", "00", " " * 10, "00", " " * 10, "ZZ", "PAYER".ljust(15), "ZZ", "CLINIC".ljust(15),
        "261201", "1253", "^", "00501", ctrl, "0", "T", s,
    ]  # fmt: skip
    return e.join(parts) + t


def build(sets, e="*", s=":", t="~", nl="", ctrl="000000905", gctrl="77"):
    """sets: a list of lists of segments (strings with * and : as written below)."""

    def fix(seg):
        return seg.replace("*", e).replace(":", s)

    out = [isa(e, s, t, ctrl)]
    out.append(fix(f"GS*HP*PAYER*CLINIC*20261201*1253*{gctrl}*X*005010X221A1") + t)
    for n, body in enumerate(sets, start=1):
        num = f"{n:04d}"
        segs = ["ST*835*" + num, *body]
        segs.append(f"SE*{len(segs) + 1}*{num}")
        out.extend(fix(x) + t for x in segs)
    out.append(fix(f"GE*{len(sets)}*{gctrl}") + t)
    out.append(fix("IEA*1*" + ctrl) + t)
    return nl.join(out).encode()


SET_ONE = [
    "BPR*I*19.99*C*CHK************20261130",
    "N1*PR*ACME HEALTH",
    "CLP*C100*4*100.10*0*20.05*12*PAY-1",
    "NM1*QC*1*DOE*JANE****MI*M123",
    "CAS*CO*50*80.05*1*45*0.50",
    "SVC*HC:J0135*60.00*0",
    "CAS*PR*2*20.05",
    "LQ*HE*N130",
]
SET_TWO = [
    "BPR*I*5.00*C*CHK************20261201",
    "N1*PR*OTHER PAYER",
    "CLP*C200*1*0.29*0.29*0*12*PAY-2",
    "NM1*QC*1*ROE*RICK",
    "NM1*IL*1*ROE*PAT****MI*INS9",
]


def test_two_sets_with_other_separators_give_exact_claims():
    data = build([SET_ONE, SET_TWO], e="+", s="<", t="!", nl="\n")
    claims = parse.parse(data)
    assert claims == [
        Claim(
            payer="ACME HEALTH",
            payment_date=date(2026, 11, 30),
            clinic_claim_number="C100",
            payer_claim_number="PAY-1",
            member_name="DOE, JANE",
            member_id="M123",
            status="4",
            charge_cents=10010,
            paid_cents=0,
            adjustments=(
                ("CO", "50", 8005, ""),
                ("CO", "45", 50, ""),
                ("PR", "2", 2005, "HC<J0135".replace("<", ":")),
            ),
            remarks=("N130",),
        ),
        Claim(
            payer="OTHER PAYER",
            payment_date=date(2026, 12, 1),
            clinic_claim_number="C200",
            payer_claim_number="PAY-2",
            member_name="ROE, RICK",
            member_id="INS9",
            status="1",
            charge_cents=29,
            paid_cents=29,
            adjustments=(),
            remarks=(),
        ),
    ]
    assert claims[0].lines == (("HC:J0135", 6000, 0),)


def test_default_separators_with_crlf_between_segments():
    claims = parse.parse(build([SET_ONE], nl="\r\n"))
    assert [c.clinic_claim_number for c in claims] == ["C100"]


def test_amounts_are_decimal_never_float():
    # 0.29 * 100 and 1.15 * 100 are not whole in a float
    assert parse.cents("0.29") == 29
    assert parse.cents("1.15") == 115
    assert parse.cents("9007199254740993.01") == 900719925474099301
    assert parse.cents("-12.5") == -1250


@pytest.mark.parametrize("bad", ["abc", "1e2", "NaN", "1.234", "", "1,5", " 3"])
def test_cents_refuses_what_is_not_an_amount(bad):
    with pytest.raises(EraRefused):
        parse.cents(bad)


def refused(data):
    with pytest.raises(EraRefused):
        parse.parse(data)


def test_refused_files_give_no_claim():
    good = build([SET_ONE])
    assert parse.parse(good)  # precondition: the file is fine before each damage
    text = good.decode()
    cuts = {
        "cut": good[: len(good) // 2],
        "cut before IEA": good[: good.rindex(b"IEA")],
        "no terminator at end": good[:-1],
        "se01": text.replace("SE*10*0001", "SE*9*0001").encode(),
        "st02": text.replace("SE*10*0001", "SE*10*0002").encode(),
        "gs06": text.replace("GE*1*77", "GE*1*78").encode(),
        "isa13": text.replace("IEA*1*000000905", "IEA*1*000000906").encode(),
        "not 835": text.replace("ST*835", "ST*837").encode(),
        "bad amount": text.replace("*100.10*", "*abc*").encode(),
        "bad cas amount": text.replace("*80.05*", "*8x*").encode(),
        "no isa": b" " + good,
        "control byte": text.replace("ACME", "AC\x07ME").encode(),
        "empty": b"",
        "over 20 MB": good + b"\n" * (20 * 1024 * 1024),
    }
    assert text.count("SE*10*0001") == 1  # the damages above really changed the file
    for name, data in cuts.items():
        assert data != good, name
        with pytest.raises(EraRefused):
            parse.parse(data)


def test_control_byte_that_is_a_separator_is_allowed():
    data = build([SET_ONE], t="\x1c", s="\x1d", e="*")
    assert len(parse.parse(data)) == 1


def test_line_break_inside_an_element_refuses_the_whole_file():
    for inner in ["\n", "\r", "\r\n"]:
        refused(
            build([SET_ONE, SET_TWO]).replace(b"ACME HEALTH", b"ACME" + inner.encode() + b"HEALTH")
        )
        refused(build([SET_ONE]).replace(b"DOE*JANE", b"DO" + inner.encode() + b"E*JANE"))
        refused(build([SET_ONE]).replace(b"N130", b"N1" + inner.encode() + b"30"))
        refused(build([SET_ONE]).replace(b"C100", b"C100" + inner.encode()))
