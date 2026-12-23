"""The API key: one file the user alone can read, outside every case folder."""

import json
import os
from math import isfinite
from pathlib import Path

from denial_appeals.ehr.fhir import check_base_url
from denial_appeals.llm.account import CREDIT, KEY
from denial_appeals.web.store import Refused, write_atomic

MAX_KEY_CHARS = 500


def _file(home: Path) -> Path:
    return Path(home) / "settings" / "api_key"


def api_key(home: Path) -> str | None:
    path = _file(home)
    try:
        if path.is_symlink():
            return None
        key = path.read_text().strip()
    except OSError:
        return None
    return key or None


def set_api_key(home: Path, key: str) -> None:
    key = key.strip() if isinstance(key, str) else ""
    if not key or len(key) > MAX_KEY_CHARS or any(c.isspace() or not c.isprintable() for c in key):
        raise Refused("The key is empty or has characters a key does not have.")
    folder = _file(home).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    write_atomic(_file(home), key.encode(), 0o600)
    set_key_problem(home, None)  # what was wrong with the key before says nothing of this one


def _problem_file(home: Path) -> Path:
    return Path(home) / "settings" / "key_problem.json"


def key_problem(home: Path) -> str | None:
    """KEY or CREDIT when the Claude API refused the stored key's calls, else None."""
    path = _problem_file(home)
    try:
        if path.is_symlink():
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    problem = data.get("problem") if isinstance(data, dict) else None
    return problem if problem in (KEY, CREDIT) else None


def set_key_problem(home: Path, problem: str | None) -> None:
    path = _problem_file(home)
    if problem is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(path, json.dumps({"problem": problem}).encode(), 0o600)


def last4(key: str | None) -> str | None:
    return key[-4:] if key else None


SENDER_FIELDS = ("sender_name", "sender_role", "clinic_name")
MAX_SENDER_CHARS = 200


def _sender_file(home: Path) -> Path:
    return Path(home) / "settings" / "sender.json"


def sender(home: Path) -> dict | None:
    """The name, role and clinic that sign a letter, or None while any of them is missing."""
    path = _sender_file(home)
    try:
        if path.is_symlink():
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    found = {k: data.get(k) for k in SENDER_FIELDS}
    if not all(isinstance(v, str) and v.strip() for v in found.values()):
        return None
    return found


def set_sender(home: Path, values: dict) -> None:
    clean = {}
    for key in SENDER_FIELDS:
        value = values.get(key)
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            raise Refused(f"The field {key} is required.")
        if len(value) > MAX_SENDER_CHARS or any(not c.isprintable() for c in value):
            raise Refused(f"The field {key} must be one short line.")
        clean[key] = value
    folder = _sender_file(home).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(_sender_file(home), json.dumps(clean).encode(), 0o600)


QUEUE_DEFAULT_LIMIT_USD = 20
QUEUE_MAX_LIMIT_USD = 10_000
MAX_TOKEN_CHARS = 4000


def _queue_file(home: Path) -> Path:
    return Path(home) / "settings" / "queue.json"


def _limit_of(value: object) -> float | int | None:
    """A daily limit from a number or a number written as text, or None when it is neither."""
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not isfinite(value) or value < 0 or value > QUEUE_MAX_LIMIT_USD:
        return None
    return value


def queue_settings(home: Path) -> dict:
    """The record system's address and token and the day's limit; defaults for what is unset."""
    found = {"ehr_url": "", "ehr_token": "", "daily_limit_usd": QUEUE_DEFAULT_LIMIT_USD}
    path = _queue_file(home)
    try:
        if path.is_symlink():
            return found
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return found
    if not isinstance(data, dict):
        return found
    for key in ("ehr_url", "ehr_token"):
        if isinstance(data.get(key), str):
            found[key] = data[key]
    stored = data.get("daily_limit_usd")
    limit = None if isinstance(stored, str) else _limit_of(stored)
    if limit is not None:
        found["daily_limit_usd"] = limit
    return found


def set_queue_settings(home: Path, values: dict) -> None:
    """Keep the settings the values give; one the values leave out stays as it was.

    An empty address clears the record system. An empty token keeps the one stored.
    """
    new = queue_settings(home)
    if "ehr_url" in values:
        url = values["ehr_url"]
        if isinstance(url, str) and not url.strip():
            new["ehr_url"] = ""
        else:
            try:
                new["ehr_url"] = check_base_url(url)
            except ValueError as error:
                raise Refused(str(error)) from None
    token = values.get("ehr_token")
    if token is not None and token != "":
        if (
            not isinstance(token, str)
            or len(token) > MAX_TOKEN_CHARS
            or any(c.isspace() or not c.isprintable() for c in token)
        ):
            raise Refused("The token has characters a token does not have.")
        new["ehr_token"] = token
    if "daily_limit_usd" in values:
        limit = _limit_of(values["daily_limit_usd"])
        if limit is None:
            raise Refused(f"The daily limit is a number from 0 to {QUEUE_MAX_LIMIT_USD:,}.")
        new["daily_limit_usd"] = limit
    folder = _queue_file(home).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    write_atomic(_queue_file(home), json.dumps(new).encode(), 0o600)
