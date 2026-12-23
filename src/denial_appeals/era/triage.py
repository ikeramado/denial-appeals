"""Pick out a denied claim from its adjustments and route it to the agent or to staff."""

from dataclasses import dataclass

from denial_appeals.era.parse import Claim

ORDINARY = frozenset({"45", "1", "2", "3", "253"})
AGENT_CODES = ("50", "197", "198")

MEANINGS = {
    "50": "Payer says the service was not medically necessary: the agent drafts an appeal "
    "and a person reviews it first.",
    "197": "No prior authorization was on file: the agent drafts an appeal and staff check "
    "whether one was ever obtained.",
    "198": "The authorized amount of care was exceeded: the agent drafts an appeal and staff "
    "check what was authorized.",
    "4": "The procedure code does not fit its modifier: staff check the modifier and "
    "resubmit a corrected claim.",
    "11": "The diagnosis does not fit the procedure: staff check the coding against the chart "
    "and resubmit if it was wrong.",
    "16": "The claim lacks information or has a billing error: staff read the remark codes, "
    "fix the claim and resubmit it.",
    "18": "The payer already received this claim: staff look for the first payment and do not "
    "resubmit it.",
    "22": "Another payer should pay first: staff check the patient's coverage and bill the "
    "right payer.",
    "26": "The service date was before coverage began: staff verify the eligibility dates "
    "with the patient.",
    "27": "Coverage had ended by the service date: staff verify eligibility and bill the right "
    "payer or the patient.",
    "29": "The filing deadline passed: staff look for proof of timely filing and appeal with "
    "it if they have it.",
    "31": "The payer could not match the patient as its member: staff check name, birth date "
    "and member id, then resubmit.",
    "96": "The plan does not cover this service: staff read the plan's terms and decide "
    "whether an appeal makes sense.",
    "97": "The payer folds this service into another one it paid: staff check whether a "
    "modifier makes it separate.",
    "109": "The claim belongs to another payer: staff find the right payer and send the claim "
    "there.",
    "119": "The benefit maximum for this period is used up: staff check the plan's limit and "
    "tell the patient.",
    "204": "The patient's current plan does not cover this service: staff check the benefit "
    "and the plan year.",
    "242": "The provider was outside the plan's network: staff check network status and the "
    "patient's options.",
}


@dataclass(frozen=True)
class Denial:
    claim: Claim
    route: str
    reason_code: str
    denied_cents: int
    meaning: str


def _unpaid(charge: int, paid: int) -> bool:
    return charge > 0 and paid == 0


def triage(claim: Claim) -> Denial | None:
    claim_unpaid = _unpaid(claim.charge_cents, claim.paid_cents)
    unpaid_procs = {p for p, charge, paid in claim.lines if _unpaid(charge, paid)}
    known_procs = {p for p, _, _ in claim.lines}
    totals: dict[str, int] = {}
    for n, (_group, code, amount, proc) in enumerate(claim.adjustments):
        if code in ORDINARY:
            continue
        idx = claim.adjustment_lines[n] if n < len(claim.adjustment_lines) else None
        if idx is not None and 0 <= idx < len(claim.lines):
            counts = _unpaid(claim.lines[idx][1], claim.lines[idx][2])
        elif idx is not None:
            counts = claim_unpaid
        elif proc and proc in known_procs:
            counts = proc in unpaid_procs
        else:
            counts = claim_unpaid
        if counts:
            totals[code] = totals.get(code, 0) + amount
    if not totals:
        return None
    reason = next((c for c in AGENT_CODES if c in totals), None)
    if reason is None:
        reason = max(totals, key=lambda c: totals[c])  # first in file wins a tie
    return Denial(
        claim=claim,
        route="agent" if reason in AGENT_CODES else "staff",
        reason_code=reason,
        denied_cents=sum(totals.values()),
        meaning=MEANINGS.get(reason, f"Code {reason}: look it up in the payer's list"),
    )
