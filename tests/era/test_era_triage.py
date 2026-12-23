import pytest

from denial_appeals.era.parse import Claim
from denial_appeals.era.triage import MEANINGS, triage

STAFF = [
    "4",
    "11",
    "16",
    "18",
    "22",
    "26",
    "27",
    "29",
    "31",
    "96",
    "97",
    "109",
    "119",
    "204",
    "242",
]
AGENT = ["50", "197", "198"]


def claim(adj, charge=10000, paid=0, lines=()):
    return Claim(
        payer="P", payment_date=None, clinic_claim_number="C1", payer_claim_number="P1",
        member_name="Doe, Jane", member_id="M1", status="1", charge_cents=charge,
        paid_cents=paid, adjustments=tuple(adj), remarks=(), lines=tuple(lines),
    )  # fmt: skip


@pytest.mark.parametrize("code", ["45", "1", "2", "3", "253"])
@pytest.mark.parametrize("group", ["CO", "PR"])
def test_ordinary_codes_are_not_denials(code, group):
    assert triage(claim([(group, code, 5000, "")])) is None


@pytest.mark.parametrize("code", ["50", "96", "B7", "999", "0", "44", "254"])
@pytest.mark.parametrize("group", ["CO", "PR", "OA", "PI"])
def test_any_other_code_in_any_group_is_a_denial(code, group):
    d = triage(claim([(group, code, 5000, "")]))
    assert d is not None
    assert d.reason_code == code
    assert d.denied_cents == 5000


def test_paid_or_zero_charge_claim_is_not_denied():
    assert triage(claim([("CO", "50", 100, "")], paid=1)) is None
    assert triage(claim([("CO", "50", 100, "")], charge=0)) is None
    assert triage(claim([])) is None


def test_unpaid_line_of_a_paid_claim_is_denied_but_not_its_paid_line():
    lines = [("HC:A", 5000, 0), ("HC:B", 5000, 5000)]
    adj = [("CO", "96", 5000, "HC:A"), ("CO", "16", 700, "HC:B"), ("CO", "45", 9, "")]
    d = triage(claim(adj, charge=10000, paid=5000, lines=lines))
    assert d is not None
    assert (d.reason_code, d.denied_cents) == ("96", 5000)
    paid_only = [("CO", "16", 700, "HC:B")]
    assert triage(claim(paid_only, paid=5000, lines=lines)) is None


def test_one_denial_sums_codes_and_picks_the_largest_then_the_first():
    d = triage(claim([("CO", "16", 100, ""), ("CO", "96", 300, ""), ("PR", "29", 300, "")]))
    assert (d.reason_code, d.denied_cents) == ("96", 700)
    tie = triage(claim([("CO", "29", 300, ""), ("CO", "96", 300, "")]))
    assert tie.reason_code == "29"


def test_agent_code_wins_over_a_larger_amount_in_list_order():
    adj = [("CO", "96", 9000, ""), ("CO", "198", 1, ""), ("CO", "197", 2, ""), ("CO", "50", 0, "")]
    d = triage(claim(adj))
    assert d.reason_code == "50"
    assert d.route == "agent"
    assert d.denied_cents == 9003
    assert triage(claim(adj[:3])).reason_code == "197"
    assert triage(claim(adj[:2])).reason_code == "198"


@pytest.mark.parametrize("code", AGENT)
def test_agent_codes_route_to_agent(code):
    assert triage(claim([("CO", code, 100, "")])).route == "agent"


@pytest.mark.parametrize("code", STAFF)
def test_staff_codes_route_to_staff(code):
    assert triage(claim([("CO", code, 100, "")])).route == "staff"


def test_unknown_code_goes_to_staff_with_look_it_up_meaning():
    d = triage(claim([("CO", "B99", 100, "")]))
    assert d.route == "staff"
    assert d.meaning == "Code B99: look it up in the payer's list"


def test_claim_with_both_kinds_goes_to_agent():
    d = triage(claim([("CO", "96", 9000, ""), ("CO", "50", 1, "")]))
    assert d.route == "agent"


def test_each_named_code_has_its_own_short_meaning_with_one_stop():
    codes = AGENT + STAFF
    assert len(codes) == 18
    seen = set()
    for code in codes:
        text = triage(claim([("CO", code, 100, "")])).meaning
        assert text == MEANINGS[code]
        assert 0 < len(text) <= 160, code
        assert text.count(".") == 1 and text.endswith("."), code
        seen.add(text)
    assert len(seen) == 18
