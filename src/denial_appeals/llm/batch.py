"""Run a set of requests through the Message Batches API and come back with one result each."""

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

POLL_SECONDS = 30
MAX_POLLS = 2880  # one day of polling; then BatchNotEnded, with `state` kept to resume


class StateMismatch(RuntimeError):
    """`state` names a batch made from other requests."""


class BatchNotEnded(RuntimeError):
    """The batch did not end within MAX_POLLS polls."""


@dataclass(frozen=True)
class Result:
    data: dict | None = None
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


def requests_hash(requests: dict[str, dict]) -> str:
    text = json.dumps(requests, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _parse(item) -> Result:
    result = item.result
    kind = result.type
    if kind != "succeeded":
        return Result(error=kind)
    message = result.message
    usage = getattr(message, "usage", None)
    tokens = {
        "input_tokens": getattr(usage, "input_tokens", 0) or 0,
        "output_tokens": getattr(usage, "output_tokens", 0) or 0,
    }
    if message.stop_reason != "end_turn":
        return Result(error=str(message.stop_reason), **tokens)
    texts = [b.text for b in message.content if getattr(b, "type", None) == "text"]
    if not texts:
        return Result(error="bad_json", **tokens)
    try:
        data = json.loads(texts[-1])
    except ValueError:
        return Result(error="bad_json", **tokens)
    if not isinstance(data, dict):
        return Result(error="bad_json", **tokens)
    return Result(data=data, **tokens)


def _batch_id(client, requests: dict[str, dict], state: Path) -> str:
    digest = requests_hash(requests)
    if state.exists():
        saved = json.loads(state.read_text())
        if saved.get("hash") != digest:
            raise StateMismatch(f"{state} holds a batch of other requests; delete it to start anew")
        return saved["batch_id"]
    batch = client.messages.batches.create(
        requests=[{"custom_id": k, "params": v} for k, v in requests.items()]
    )
    state.write_text(json.dumps({"batch_id": batch.id, "hash": digest}))
    return batch.id


def run(client, requests: dict[str, dict], state: Path, sleep=time.sleep) -> dict[str, Result]:
    """Return one Result per request id. API errors propagate and `state` is kept."""
    state = Path(state)
    batch_id = _batch_id(client, requests, state)
    for _ in range(MAX_POLLS):
        if client.messages.batches.retrieve(batch_id).processing_status == "ended":
            break
        sleep(POLL_SECONDS)
    else:
        raise BatchNotEnded(f"batch {batch_id} did not end after {MAX_POLLS} polls")
    out = {key: Result(error="missing") for key in requests}
    for item in client.messages.batches.results(batch_id):
        if item.custom_id in out:
            out[item.custom_id] = _parse(item)
    return out
