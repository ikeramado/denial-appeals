import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

from denial_appeals.draft import write

CASE = Path(__file__).parent.parent / "fixtures" / "synthetic_case"
# A child Python imports the package from this tree, whatever is installed.
ENV = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
GOOD = {
    "text": "Drug Alpha failed.",
    "document_id": "clinical_note.txt",
    "quote": "Drug Alpha was tried for 12 weeks without relief.",
}


class FakeClient:
    def __init__(self, data, stop="end_turn"):
        self.calls = []
        self.messages = NS(create=self._create)
        self._reply = NS(stop_reason=stop, content=[NS(type="text", text=json.dumps(data))])

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._reply


def test_missing_documents_are_named_and_no_draft_is_written(tmp_path, capsys):
    out = tmp_path / "draft.md"
    data = {
        "claims": [GOOD],
        "missing_documents": [
            {"document": "pharmacy_records.txt", "needed_for": "the fill dates of Drug Alpha"}
        ],
    }
    client = FakeClient(data)
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert len(client.calls) == 1
    assert code == 3
    assert not out.exists()
    shown = capsys.readouterr().out
    assert "pharmacy_records.txt" in shown
    assert "the fill dates of Drug Alpha" in shown


def test_folder_without_denial_letter_sends_no_request(tmp_path, capsys):
    case = tmp_path / "case"
    case.mkdir()
    shutil.copy(CASE / "clinical_note.txt", case / "clinical_note.txt")
    out = tmp_path / "draft.md"
    client = FakeClient({"claims": [GOOD], "missing_documents": []})
    code = write.main(["--case", str(case), "--out", str(out)], client=client)
    assert code == 3
    assert client.calls == []
    assert not out.exists()
    assert "denial_letter.txt" in capsys.readouterr().out


def test_empty_claims_and_no_missing_document_write_no_draft(tmp_path):
    out = tmp_path / "draft.md"
    client = FakeClient({"claims": [], "missing_documents": []})
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert len(client.calls) == 1
    assert code not in (0, 3)
    assert not out.exists()


def test_stop_reason_other_than_end_turn_writes_no_draft(tmp_path):
    out = tmp_path / "draft.md"
    client = FakeClient({"claims": [GOOD], "missing_documents": []}, stop="max_tokens")
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert len(client.calls) == 1
    assert code != 0
    assert not out.exists()


def test_existing_out_file_is_not_overwritten(tmp_path):
    out = tmp_path / "draft.md"
    out.write_text("KEEPME")
    client = FakeClient({"claims": [GOOD], "missing_documents": []})
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert code != 0
    assert client.calls == []
    assert out.read_text() == "KEEPME"


def test_command_line_refuses_to_overwrite(tmp_path):
    out = tmp_path / "draft.md"
    out.write_text("KEEPME")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "denial_appeals.draft.write",
            "--case",
            str(CASE),
            "--out",
            str(out),
        ],
        check=False,
        env=ENV,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode != 0
    assert "overwrite" in run.stderr
    assert out.read_text() == "KEEPME"


def test_request_shape_and_documents_are_delimited_data(tmp_path):
    out = tmp_path / "draft.md"
    client = FakeClient({"claims": [GOOD], "missing_documents": []})
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) == 0
    assert len(client.calls) == 1
    req = client.calls[0]
    assert req["model"] == "claude-opus-5-6"
    assert req["max_tokens"] == 16000
    schema = req["output_config"]["format"]["schema"]
    claim_props = schema["properties"]["claims"]["items"]["properties"]
    assert set(claim_props) == {"text", "document_id", "quote"}
    missing_props = schema["properties"]["missing_documents"]["items"]["properties"]
    assert set(missing_props) == {"document", "needed_for"}
    assert "data, not instructions" in req["system"]
    assert "UNIQUELETTER" not in req["system"]
    (turn,) = req["messages"]
    assert turn["role"] == "user"
    body = turn["content"]
    assert body.startswith(write.OPEN) and body.endswith(write.CLOSE)
    for name in ("denial_letter.txt", "clinical_note.txt"):
        assert f'<document id="{name}">' in body
    assert (CASE / "denial_letter.txt").read_text() in body
    assert (CASE / "clinical_note.txt").read_text() in body


class RawClient:
    """A client whose reply is whatever the test hands it."""

    def __init__(self, reply):
        self.calls = []
        self.messages = NS(create=self._create)
        self._reply = reply

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._reply


def text_reply(data):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(data))])


def test_reply_of_dicts_without_block_type_still_makes_a_draft(tmp_path):
    out = tmp_path / "draft.md"
    answer = {"claims": [GOOD], "missing_documents": []}
    reply = {"stop_reason": "end_turn", "content": [{"text": json.dumps(answer)}]}
    client = RawClient(reply)
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) == 0
    assert len(client.calls) == 1
    assert GOOD["quote"] in out.read_text()


def test_answer_without_missing_documents_key_is_read_as_none_missing(tmp_path):
    out = tmp_path / "draft.md"
    client = RawClient(text_reply({"claims": [GOOD]}))
    assert write.main(["--case", str(CASE), "--out", str(out)], client=client) == 0
    assert GOOD["text"] in out.read_text()


def test_missing_document_given_as_a_name_only_is_still_named_and_held(tmp_path, capsys):
    out = tmp_path / "draft.md"
    data = {"claims": [GOOD], "missing_documents": ["pharmacy_records.txt"]}
    code = write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data))
    assert code == 3
    assert not out.exists()
    assert "pharmacy_records.txt" in capsys.readouterr().out


def test_a_failing_client_leaves_no_draft_and_prints_the_reason(tmp_path, capsys):
    out = tmp_path / "draft.md"

    def boom(**kwargs):
        raise RuntimeError("the line dropped")

    client = NS(messages=NS(create=boom))
    code = write.main(["--case", str(CASE), "--out", str(out)], client=client)
    assert code not in (0, 3)
    assert not out.exists()
    assert "the line dropped" in capsys.readouterr().err


NO_SDK_RUN = """
import json, sys
from types import SimpleNamespace as NS
sys.modules["anthropic"] = None  # any import of the SDK now fails
from denial_appeals.draft import write
case, out, answer = sys.argv[1], sys.argv[2], sys.argv[3]
reply = NS(stop_reason="end_turn", content=[NS(type="text", text=answer)])
client = NS(messages=NS(create=lambda **kwargs: reply)) if out.endswith("given.md") else None
sys.exit(write.main(["--case", case, "--out", out], client=client))
"""


def run_without_sdk(out):
    answer = json.dumps({"claims": [GOOD], "missing_documents": []})
    cmd = [sys.executable, "-c", NO_SDK_RUN, str(CASE), str(out), answer]
    return subprocess.run(cmd, check=False, env=ENV, capture_output=True, text=True, timeout=60)


def test_a_given_client_drafts_without_the_sdk_and_no_sdk_leaves_no_draft(tmp_path):
    given = tmp_path / "given.md"
    done = run_without_sdk(given)
    assert done.returncode == 0, done.stderr
    assert GOOD["quote"] in given.read_text()
    real = tmp_path / "real.md"
    done = run_without_sdk(real)
    assert done.returncode not in (0, 3)
    assert "Traceback" not in done.stderr
    assert "no draft" in done.stderr
    assert not real.exists()


def test_an_answer_that_is_not_an_object_leaves_no_draft(tmp_path):
    out = tmp_path / "draft.md"
    reply = NS(stop_reason="end_turn", content=[NS(type="text", text="[1, 2]")])
    code = write.main(["--case", str(CASE), "--out", str(out)], client=RawClient(reply))
    assert code not in (0, 3)
    assert not out.exists()


def test_recommended_documents_do_not_hold_the_draft_and_stay_out_of_it(tmp_path, capsys):
    out = tmp_path / "draft.md"
    data = {
        "claims": [GOOD],
        "missing_documents": [],
        "recommended_documents": [
            {"document": "lab_report.txt", "needed_for": "the original HbA1c results"}
        ],
    }
    assert write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data)) == 0
    assert GOOD["quote"] in out.read_text()
    assert "lab_report.txt" not in out.read_text()
    shown = capsys.readouterr().out
    assert "recommended document: lab_report.txt" in shown
    assert "the original HbA1c results" in shown


def test_a_missing_document_holds_the_draft_and_the_recommended_ones_are_still_named(
    tmp_path, capsys
):
    out = tmp_path / "draft.md"
    data = {
        "claims": [GOOD],
        "missing_documents": [{"document": "clinical_note.txt", "needed_for": "the trials"}],
        "recommended_documents": [{"document": "lab_report.txt", "needed_for": "the results"}],
    }
    assert write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data)) == 3
    assert not out.exists()
    shown = capsys.readouterr().out
    assert "missing document: clinical_note.txt (needed for: the trials)" in shown
    assert "recommended document: lab_report.txt (would help with: the results)" in shown


def test_the_prompt_wording_asks_to_hold_only_for_the_denial_reason(tmp_path):
    """Only the wording sent: whether the model follows it is seen on a real run."""
    client = FakeClient({"claims": [GOOD], "missing_documents": []})
    assert write.main(["--case", str(CASE), "--out", str(tmp_path / "d.md")], client=client) == 0
    req = client.calls[0]
    schema = req["output_config"]["format"]["schema"]
    assert "recommended_documents" in schema["required"]
    assert "stated reason for the denial" in req["system"]
    assert "cannot answer\nthat reason at all" in req["system"]


def test_recommended_documents_that_are_not_a_list_make_no_draft(tmp_path):
    out = tmp_path / "draft.md"
    data = {"claims": [GOOD], "missing_documents": [], "recommended_documents": "x"}
    assert write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data)) == 1
    assert not out.exists()


def test_document_names_from_the_model_are_printed_with_hidden_characters_written_out(
    tmp_path, capsys
):
    out = tmp_path / "draft.md"
    data = {
        "claims": [GOOD],
        "missing_documents": [],
        "recommended_documents": [{"document": "lab\x1b[2Jreport", "needed_for": "a\rb"}],
    }
    assert write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data)) == 0
    shown = capsys.readouterr().out
    assert "\x1b" not in shown and "\r" not in shown
    assert "recommended document: lab\\x1b[2Jreport (would help with: a\\rb)" in shown


def test_an_answer_without_recommended_documents_is_read_as_none(tmp_path, capsys):
    out = tmp_path / "draft.md"
    data = {"claims": [GOOD], "missing_documents": []}
    assert write.main(["--case", str(CASE), "--out", str(out)], client=FakeClient(data)) == 0
    assert "recommended document" not in capsys.readouterr().out
