import ast
from pathlib import Path

from denial_appeals.approval import log as approval_log
from denial_appeals.approval import state

SRC = Path(state.__file__).resolve().parents[1]

NETWORK = {
    "urllib",
    "http",
    "socket",
    "smtplib",
    "ftplib",
    "requests",
    "httpx",
    "httpx2",
    "anthropic",
}
ALLOWED = (
    "data/download.py",
    "llm/",
    "facts/extract.py",
    "agent/judge.py",
    "draft/write.py",
    "ehr/fhir.py",
    "invented/load.py",  # sends invented bundles, and only to 127.0.0.1, localhost or ehr
)


def test_the_only_states_are_draft_and_approved_and_ready():
    assert state.STATES == ("draft", "approved and ready")
    assert approval_log.EVENTS == ("approved", "changed")


def test_network_modules_are_imported_only_by_the_allowed_files():
    found = {}
    files = sorted(SRC.rglob("*.py"))
    assert len(files) > 10
    for path in files:
        relative = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".")[0] in NETWORK:
                    found.setdefault(relative, set()).add(name)
    assert "draft/write.py" in found and "data/download.py" in found
    for relative in found:
        assert relative.startswith(ALLOWED), relative
