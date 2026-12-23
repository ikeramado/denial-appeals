"""The model steps of a case, each ending in a result or a reason in plain words.

A step that fails raises StepFailed; the caller stores nothing then.
"""

import sys
from datetime import date

from denial_appeals.agent import formula
from denial_appeals.agent.formula import PERSON_DECIDES
from denial_appeals.agent.judge import APPEAL, DO_NOT_APPEAL, FIELDS, NOT_ENOUGH
from denial_appeals.docs.read import Refused as UnreadableDocument
from denial_appeals.docs.read import read_document
from denial_appeals.draft.letter import LetterFields, LetterRefused, render_letter
from denial_appeals.draft.write import Drafted, DraftFailed, draft
from denial_appeals.facts.extract import extract_one

ANSWER_WORDS = {
    APPEAL: "Appeal",
    PERSON_DECIDES: "Low chance: you decide",
    DO_NOT_APPEAL: "Do not appeal",  # stored by the versions that asked a language model
    NOT_ENOUGH: "Not enough information",
}
FACT_LABELS = {
    "age_range": "Age range",
    "requested_service": "Requested service",
    "diagnosis": "Diagnosis",
    "history": "History",
    "prior_treatments": "Prior treatments",
    "plan_denial_reason": "The plan's reason for the denial",
}
MEASURED_ON = (
    "The probability is the chance of winning California's Independent Medical Review, not the "
    "chance that the plan accepts this letter. A fixed formula works it out from the facts. It was "
    "learned from that review's Pharmacy cases of 2024 and 2025. On 626 cases of 2023, measured "
    "once, it was right in 78% (saying won every time: 75%). It was not measured on clinic "
    "documents. It is not medical or legal advice."
)
NO_KEY = "Set your Anthropic API key in Settings first."
NO_SENDER = "Set the sender's name, role and clinic in Settings first."
NO_TEXT = "Add a document first: there is no text to work from."


class StepFailed(Exception):
    """A step ended without a result; the message says why, in plain words."""


STEP_ERRORS = (
    ImportError,
    OSError,
    RuntimeError,
    LookupError,
    TypeError,
    ValueError,
    AttributeError,
    DraftFailed,
)


def _step_errors() -> tuple[type[BaseException], ...]:
    """What a failed step raises; the SDK's error class joins once the SDK is loaded."""
    sdk = sys.modules.get("anthropic")
    error = getattr(sdk, "AnthropicError", None)
    return STEP_ERRORS + (error,) if isinstance(error, type) else STEP_ERRORS


def _why(error: Exception) -> str:
    """The reason of a failure: the code's own words, else only the kind of error.

    A message that comes from the network or the SDK is not shown: it can hold request data.
    """
    if type(error).__module__.startswith("denial_appeals"):
        return str(getattr(error, "reason", None) or error)
    return f"the model call failed ({type(error).__name__})"


def read(client, name: str, data: bytes) -> str:
    try:
        return read_document(client, name, data)
    except UnreadableDocument as error:
        raise StepFailed(str(error)) from None
    except _step_errors() as error:
        raise StepFailed(f"{name}: could not be read ({type(error).__name__})") from None


def joined(texts: dict[str, str]) -> str:
    """The documents' texts, each after a line `Document: <name>`."""
    return "\n\n".join(f"Document: {name}\n{texts[name]}" for name in sorted(texts))


def recommend(client, case: dict, texts: dict[str, str]) -> dict:
    if not texts:
        raise StepFailed(NO_TEXT)
    try:
        facts, _dropped = extract_one(client, case["id"], case["age_range"], joined(texts))
        result = formula.judge(facts)
    except _step_errors() as error:
        raise StepFailed(f"No recommendation: {_why(error)}.") from None
    own = facts.to_dict()
    kept = {"answer": result.answer, "facts": {k: own[k] for k in FIELDS}}
    if result.answer == NOT_ENOUGH:  # a number made of almost no facts would say nothing
        return {**kept, "probability": None}
    return {
        **kept,
        "probability": round(result.probability, 4),
        "start": result.start,
        "points": [[p.fact, p.text, round(p.points, 2)] for p in result.points],
        "band": formula.band(result.probability),
    }


def letter_notes(drafted: Drafted) -> dict:
    """What is kept beside the letter: its claims tell later which sentences a person edited."""
    return {
        "recommended": [list(r) for r in drafted.recommended],
        "claims": [dict(c) for c in drafted.claims],
    }


def write_letter(client, case: dict, texts: dict[str, str], sender: dict) -> tuple[Drafted, str]:
    """The drafted claims and, when nothing is missing, the letter's text ('' otherwise)."""
    if not texts:
        raise StepFailed(NO_TEXT)
    try:
        drafted = draft(client, texts)
    except _step_errors() as error:
        raise StepFailed(f"No letter: {_why(error)}.") from None
    if drafted.missing:
        return drafted, ""
    fields = LetterFields(
        date=date.today().isoformat(),
        plan_name=case["plan_name"],
        member_name=case["member_name"],
        claim_number=case["claim_number"],
        service=case["service"],
        sender_name=sender["sender_name"],
        sender_role=sender["sender_role"],
        clinic_name=sender["clinic_name"],
    )
    try:
        return drafted, render_letter(drafted.claims, fields)
    except LetterRefused as error:
        raise StepFailed(f"No letter: {error}.") from None
