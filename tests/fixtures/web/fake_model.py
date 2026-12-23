"""A model client for the web tests: it answers each kind of request and never reaches a network."""

import json
from types import SimpleNamespace as NS

from denial_appeals.docs import read
from denial_appeals.draft import write
from denial_appeals.facts import extract

DENIAL = "Drug Zeta is not covered unless two preferred drugs were tried first."
NOTE = "The patient has plaque psoriasis. Drug Alpha was tried for 12 weeks without relief."


def message(data=None, stop="end_turn", raw=None):
    text = raw if raw is not None else json.dumps(data)
    return NS(stop_reason=stop, content=[NS(type="text", text=text)])


class FakeModel:
    """Records every request in `calls` as (kind, kwargs); `fail` names kinds that raise."""

    def __init__(self):
        self.calls = []
        self.fail = set()
        self.read_text = "text read from the file"
        self.extract_data = {
            "requested_service": "Drug Zeta",
            "diagnosis": "plaque psoriasis",
            "history": [],
            "prior_treatments": [NOTE],
            "plan_denial_reason": DENIAL,
        }
        self.draft_data = {
            "claims": [
                {"text": "Drug Alpha did not help.", "document_id": "note.txt", "quote": NOTE}
            ],
            "missing_documents": [],
            "recommended_documents": [
                {"document": "Pharmacy fill history", "needed_for": "the dates of each trial"}
            ],
        }
        self.messages = NS(create=self.create)

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def create(self, **kwargs):
        system = kwargs.get("system")
        kind = {
            read.SYSTEM: "read",
            extract.SYSTEM: "extract",
            write.SYSTEM: "draft",
        }[system]
        self.calls.append((kind, kwargs))
        if kind in self.fail:
            raise RuntimeError(f"{kind} failed with secret-detail")
        if kind == "read":
            return message(raw=self.read_text)
        data = {
            "extract": self.extract_data,
            "draft": self.draft_data,
        }[kind]
        return message(data)
