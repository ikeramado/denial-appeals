import builtins
import hashlib
import json
import os
import pty
import subprocess
import sys

import pytest

from denial_appeals.approval import cli, state
from denial_appeals.approval import log as approval_log


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeTty:
    def isatty(self):
        return True


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", FakeTty())


def answer_with(monkeypatch, text):
    monkeypatch.setattr(builtins, "input", lambda prompt="": text)


def approve(draft, log, by="Pat"):
    return cli.main(["approve", str(draft), "--log", str(log), "--by", by])


def test_status_is_ready_only_for_the_approved_bytes(tmp_path):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"Dear plan\n")
    assert state.status(draft, log) == "draft"
    approval_log.append(log, "approved", state.draft_key(draft), sha(b"Dear plan\n"), "Pat")
    assert state.status(draft, log) == "approved and ready"
    for changed in (b"Dear plan", b"Dear plan\n\n", b"Dear plan.\n", b"dear plan\n"):
        draft.write_bytes(changed)
        assert state.status(draft, log) == "draft"


def test_going_back_after_a_recorded_change_stays_draft(tmp_path):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"one\n")
    approval_log.append(log, "approved", state.draft_key(draft), sha(b"one\n"), "Pat")
    draft.write_bytes(b"two\n")
    assert cli.main(["status", str(draft), "--log", str(log)]) == 0
    draft.write_bytes(b"one\n")
    assert state.status(draft, log) == "draft"
    approval_log.append(log, "approved", state.draft_key(draft), sha(b"one\n"), "Pat")
    assert state.status(draft, log) == "approved and ready"


def test_status_of_a_missing_or_linked_draft_is_draft(tmp_path):
    real = tmp_path / "real.txt"
    real.write_bytes(b"x")
    link = tmp_path / "link.txt"
    link.symlink_to(real)
    log = tmp_path / "log.jsonl"
    approval_log.append(log, "approved", state.draft_key(link), sha(b"x"), "Pat")
    assert state.status(link, log) == "draft"
    assert state.status(tmp_path / "none.txt", log) == "draft"


def test_approve_shows_text_and_hash_and_records_on_matching_answer(
    tmp_path, tty, monkeypatch, capsys
):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"Whole appeal text\n")
    digest = sha(b"Whole appeal text\n")
    answer_with(monkeypatch, digest[:12])
    assert approve(draft, log) == 0
    out = capsys.readouterr().out
    assert "Whole appeal text" in out
    assert digest in out
    entries = approval_log.read(log)
    assert [e["event"] for e in entries] == ["approved"]
    assert entries[0]["sha256"] == digest
    assert entries[0]["by"] == "Pat"
    assert state.status(draft, log) == "approved and ready"


@pytest.mark.parametrize("wrong", ["", "nope", "0" * 12, "ABCDEF"])
def test_wrong_answer_records_nothing(tmp_path, tty, monkeypatch, wrong):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer_with(monkeypatch, wrong)
    assert approve(draft, log) != 0
    assert not log.exists()


def test_the_answer_must_be_the_first_12_characters_not_fewer(tmp_path, tty, monkeypatch):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer_with(monkeypatch, sha(b"text\n")[:11])
    assert approve(draft, log) != 0
    assert not log.exists()


def test_empty_name_records_nothing(tmp_path, tty, monkeypatch):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer_with(monkeypatch, sha(b"text\n")[:12])
    assert approve(draft, log, by="  ") != 0
    assert not log.exists()


def test_a_pipe_records_nothing(tmp_path):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer = sha(b"text\n")[:12] + "\n"
    run = subprocess.run(
        [sys.executable, "-m", "denial_appeals.approval.cli", "approve", str(draft),
         "--log", str(log), "--by", "Pat"],
        input=answer, capture_output=True, text=True, timeout=60, check=False,
    )
    assert run.returncode != 0
    assert not log.exists()


def test_a_real_terminal_records_and_has_no_skip_option(tmp_path):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    command = [sys.executable, "-m", "denial_appeals.approval.cli", "approve", str(draft),
               "--log", str(log), "--by", "Pat"]
    skip = subprocess.run(
        command + ["--yes"], capture_output=True, text=True, timeout=60, check=False
    )
    assert skip.returncode != 0
    assert not log.exists()
    master, slave = pty.openpty()
    process = subprocess.Popen(command, stdin=slave, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    os.close(slave)
    os.write(master, (sha(b"text\n")[:12] + "\n").encode())
    out, _ = process.communicate(timeout=60)
    os.close(master)
    assert process.returncode == 0
    assert sha(b"text\n") in out.decode()
    assert state.status(draft, log) == "approved and ready"


def test_a_file_changed_between_display_and_answer_is_not_approved(
    tmp_path, tty, monkeypatch
):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"shown text\n")
    typed = sha(b"shown text\n")[:12]

    def change_then_answer(prompt=""):
        draft.write_bytes(b"shown text!\n")
        return typed

    monkeypatch.setattr(builtins, "input", change_then_answer)
    assert approve(draft, log) != 0
    assert not log.exists()
    assert state.status(draft, log) == "draft"


def test_a_symbolic_link_is_refused(tmp_path, tty, monkeypatch):
    real = tmp_path / "real.txt"
    real.write_bytes(b"text\n")
    link = tmp_path / "link.txt"
    link.symlink_to(real)
    log = tmp_path / "log.jsonl"
    answer_with(monkeypatch, sha(b"text\n")[:12])
    assert approve(link, log) != 0
    assert not log.exists()


def test_approving_an_approved_draft_changes_nothing_and_says_so(
    tmp_path, tty, monkeypatch, capsys
):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer_with(monkeypatch, sha(b"text\n")[:12])
    assert approve(draft, log) == 0
    before = log.read_bytes()
    capsys.readouterr()
    assert approve(draft, log) == 0
    assert "already approved" in capsys.readouterr().out
    assert log.read_bytes() == before


def test_status_records_changed_once_and_events_are_only_two(tmp_path, capsys):
    draft = tmp_path / "d.txt"
    log = tmp_path / "log.jsonl"
    draft.write_bytes(b"one\n")
    approval_log.append(log, "approved", state.draft_key(draft), sha(b"one\n"), "Pat")
    command = ["status", str(draft), "--log", str(log)]
    assert cli.main(command) == 0
    assert len(approval_log.read(log)) == 1
    draft.write_bytes(b"two\n")
    assert cli.main(command) == 0
    assert cli.main(command) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "draft"
    entries = approval_log.read(log)
    assert [e["event"] for e in entries] == ["approved", "changed"]
    assert entries[1]["sha256"] == sha(b"two\n")
    with pytest.raises(approval_log.LogError):
        approval_log.append(log, "sent", state.draft_key(draft), sha(b"two\n"), "Pat")
    lines = log.read_bytes().splitlines()
    forged = json.loads(lines[1])
    forged["event"] = "sent"
    lines[1] = json.dumps(forged).encode()
    log.write_bytes(b"\n".join(lines) + b"\n")
    with pytest.raises(approval_log.LogError):
        approval_log.read(log)


def test_a_failed_append_exits_non_zero_and_leaves_draft(tmp_path, tty, monkeypatch):
    draft = tmp_path / "d.txt"
    log = tmp_path / "missing-dir" / "log.jsonl"
    draft.write_bytes(b"text\n")
    answer_with(monkeypatch, sha(b"text\n")[:12])
    assert approve(draft, log) != 0
    assert state.status(draft, log) == "draft"


def test_two_spellings_of_one_path_share_one_key_and_one_approval(tmp_path):
    (tmp_path / "sub").mkdir()
    draft = tmp_path / "d.txt"
    draft.write_bytes(b"text\n")
    other = tmp_path / "sub" / ".." / "d.txt"
    assert state.draft_key(draft) == state.draft_key(other)
    log = tmp_path / "log.jsonl"
    approval_log.append(log, "approved", state.draft_key(draft), sha(b"text\n"), "Pat")
    assert state.status(other, log) == "approved and ready"


@pytest.mark.parametrize(
    ("hidden", "written"),
    [
        (b"\x1b[8m", "\\x1b[8m"),  # an escape sequence that hides what follows
        (b"\r", "\\r"),  # goes back and writes over the line
        ("\u202e".encode(), "\\u202e"),  # turns the reading order around
        ("\u200b".encode(), "\\u200b"),  # prints nothing
        (b"\xff", "\\xff"),  # not UTF-8
    ],
)
def test_approve_writes_out_what_a_terminal_would_hide(
    tmp_path, tty, monkeypatch, capsys, hidden, written
):
    draft = tmp_path / "d.txt"
    data = "Se\u00f1or:\n\tpay ".encode() + hidden + b"nothing\n"
    draft.write_bytes(data)
    answer_with(monkeypatch, sha(data)[:12])
    assert approve(draft, tmp_path / "log.jsonl") == 0
    shown = capsys.readouterr().out
    assert f"Se\u00f1or:\n\tpay {written}nothing\n" in shown
    assert sha(data) in shown
