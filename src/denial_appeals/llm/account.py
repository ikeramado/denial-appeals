"""Tell a failure of the whole account (the key, the credit) from a failure of one call."""

KEY = "key"
CREDIT = "credit"
_KEY_STATUS = (401, 403)  # the key is wrong, ended, or may not make these calls
_CREDIT_STATUS = 402
_CREDIT_TEXT = "credit balance is too low"  # Anthropic says it with a 400


def account_problem(error: BaseException) -> str | None:
    """KEY or CREDIT when every other call would fail the same way, else None."""
    status = getattr(error, "status_code", None)
    if status in _KEY_STATUS:
        return KEY
    if status == _CREDIT_STATUS or (status == 400 and _CREDIT_TEXT in str(error).lower()):
        return CREDIT
    return None
