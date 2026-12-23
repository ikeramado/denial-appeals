import ast
import fcntl
import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

from denial_appeals.approval import cli, state
from denial_appeals.approval import log as approval_log

SRC = Path(approval_log.__file__).resolve().parents[1]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_log(tmp_path, count=3):
    log = tmp_path / "log.jsonl"
    draft = tmp_path / "d.txt"
    draft.write_bytes(b"x")
    for index in range(count):
        approval_log.append(log, "approved", state.draft_key(draft), sha(bytes([index])), "Pat")
    return draft, log


def test_each_entry_is_one_json_line_chained_by_the_previous_line_hash(tmp_path):
    _, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    assert lines.pop() == b""
    assert len(lines) == 3
    previous = "0" * 64
    for line in lines:
        entry = json.loads(line)
        assert list(entry) == ["time", "event", "draft", "sha256", "by", "previous"]
        assert entry["previous"] == previous
        previous = sha(line)


def test_log_only_opens_to_read_or_append():
    tree = ast.parse((SRC / "approval" / "log.py").read_text())
    modes = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name in ("open", "fdopen", "write_text", "write_bytes", "truncate", "unlink"):
                assert name == "open", name
                if isinstance(node.func, ast.Attribute):
                    # The opener adds the refusal of a link to the mode's own flags, no more.
                    assert ast.unparse(node) == "os.open(path, flags | os.O_NOFOLLOW, 438)"
                    continue
                assert isinstance(node.args[1], ast.Constant)
                modes.append(node.args[1].value)
    assert sorted(modes) == ["ab", "rb"]


def test_a_changed_line_is_refused_and_named(tmp_path):
    _draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    lines[0] = lines[0].replace(b"Pat", b"Eve")
    log.write_bytes(b"\n".join(lines))
    with pytest.raises(approval_log.LogError, match="line 2"):
        approval_log.read(log)


def test_a_removed_middle_line_is_refused_and_named(tmp_path):
    _draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    del lines[1]
    log.write_bytes(b"\n".join(lines))
    with pytest.raises(approval_log.LogError, match="line 2"):
        approval_log.read(log)


def test_reordered_lines_are_refused(tmp_path):
    _draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    lines[1], lines[2] = lines[2], lines[1]
    log.write_bytes(b"\n".join(lines))
    with pytest.raises(approval_log.LogError, match="line 2"):
        approval_log.read(log)


def test_every_command_refuses_an_altered_log(tmp_path, monkeypatch, capsys):
    draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    lines[0] = lines[0].replace(b"Pat", b"Eve")
    log.write_bytes(b"\n".join(lines))
    before = log.read_bytes()
    assert cli.main(["status", str(draft), "--log", str(log)]) != 0
    assert "line 2" in capsys.readouterr().err

    class Tty:
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": sha(b"x")[:12])
    assert cli.main(["approve", str(draft), "--log", str(log), "--by", "Pat"]) != 0
    assert "line 2" in capsys.readouterr().err
    assert log.read_bytes() == before
    with pytest.raises(approval_log.LogError):
        approval_log.append(log, "approved", "d", "h", "Pat")
    assert log.read_bytes() == before


def test_a_half_written_last_line_and_a_linked_log_are_refused(tmp_path):
    _draft, log = make_log(tmp_path)
    log.write_bytes(log.read_bytes() + b'{"time"')
    with pytest.raises(approval_log.LogError, match="line 4"):
        approval_log.read(log)
    link = tmp_path / "link.jsonl"
    link.symlink_to(log)
    with pytest.raises(approval_log.LogError):
        approval_log.read(link)


def test_docstring_admits_a_removed_last_line_is_undetected():
    assert "removed LAST line" in approval_log.__doc__
    assert "cannot be\ndetected" in approval_log.__doc__


def imports_of(path: Path) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.append(node.module or "")
            names += [f"{node.module}.{alias.name}" for alias in node.names]
    return names


def test_only_approval_imports_approval_and_approval_imports_no_model_code():
    outside = [p for p in SRC.rglob("*.py") if "approval" not in p.relative_to(SRC).parts]
    assert len(outside) > 10
    importers = []
    for path in outside:
        if any(n.startswith("denial_appeals.approval") for n in imports_of(path)):
            importers.append(path.relative_to(SRC).as_posix())
    assert importers == ["web/approve.py"]
    forbidden = (
        "anthropic",
        "denial_appeals.llm",
        "denial_appeals.docs",
        "denial_appeals.facts",
        "denial_appeals.agent",
        "denial_appeals.draft",
    )
    names = imports_of(SRC / "web" / "approve.py")
    assert any(n.startswith("denial_appeals.approval") for n in names)
    for name in names:
        for bad in forbidden:
            assert name != bad and not name.startswith(bad + "."), name
    inside = list((SRC / "approval").glob("*.py"))
    assert len(inside) == 4
    for path in inside:
        for name in imports_of(path):
            assert name.split(".")[0] != "anthropic", path
            assert not name.startswith("denial_appeals.llm"), path


def test_no_module_uses_a_relative_import():
    """The import tests here and in test_states.py read absolute names only."""
    files = list(SRC.rglob("*.py"))
    assert len(files) > 10
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            assert not (isinstance(node, ast.ImportFrom) and node.level), path


def test_appends_at_the_same_time_keep_the_chain_whole(tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    check = approval_log._check

    def slow_check(*args):
        entries = check(*args)
        time.sleep(0.05)  # without the lock every thread reads the same last line here
        return entries

    monkeypatch.setattr(approval_log, "_check", slow_check)
    threads = [
        threading.Thread(target=approval_log.append, args=(log, "approved", "d", "h", str(n)))
        for n in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(entry["by"] for entry in approval_log.read(log)) == ["0", "1", "2", "3"]


def test_an_append_stops_waiting_for_a_lock_that_is_never_released(tmp_path, monkeypatch):
    _draft, log = make_log(tmp_path)
    before = log.read_bytes()
    monkeypatch.setattr(approval_log, "LOCK_WAIT", 0.2)
    with open(log, "rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(approval_log.LogError, match="busy"):
            approval_log.append(log, "approved", "d", "h", "Pat")
        assert log.read_bytes() == before
    approval_log.append(log, "approved", "d", "h", "Pat")
    assert len(approval_log.read(log)) == 4


def test_an_append_refuses_a_link_put_there_after_any_earlier_look(tmp_path, monkeypatch):
    target = tmp_path / "target.jsonl"
    target.write_bytes(b"")
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    with pytest.raises(approval_log.LogError, match="symbolic link"):
        approval_log.append(link, "approved", "d", "h", "Pat")
    assert target.read_bytes() == b""


def test_an_append_through_a_dangling_link_creates_no_file(tmp_path):
    link = tmp_path / "link.jsonl"
    link.symlink_to(tmp_path / "target.jsonl")
    with pytest.raises(approval_log.LogError, match="symbolic link"):
        approval_log.append(link, "approved", "d", "h", "Pat")
    assert not (tmp_path / "target.jsonl").exists()


def test_an_altered_log_names_the_changed_line_and_the_line_that_found_it(tmp_path):
    _draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    lines[1] = lines[1].replace(b"Pat", b"Eve")
    log.write_bytes(b"\n".join(lines))
    with pytest.raises(approval_log.LogError) as found:
        approval_log.read(log)
    assert "line 3 does not follow line 2" in str(found.value)


def test_approve_through_a_pipe_still_names_the_line_of_an_altered_log(tmp_path, capsys):
    draft, log = make_log(tmp_path)
    lines = log.read_bytes().split(b"\n")
    del lines[0]
    log.write_bytes(b"\n".join(lines))
    before = log.read_bytes()
    assert cli.main(["approve", str(draft), "--log", str(log), "--by", "Pat"]) != 0
    assert "line 1" in capsys.readouterr().err
    assert log.read_bytes() == before
