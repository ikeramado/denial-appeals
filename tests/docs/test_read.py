import ast
import base64
from pathlib import Path

import pytest

from denial_appeals.docs import read

PDF = b"%PDF-1.4 invented file"
JPG = b"\xff\xd8\xff\xe0 invented photo"
PNG = b"\x89PNG invented picture"


class Fake:
    def __init__(self, reply=None, error=None):
        self.calls = []
        self.reply = (
            reply
            if reply is not None
            else {
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Line one"}, {"type": "text", "text": " two"}],
            }
        )
        self.error = error
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.reply


def test_txt_is_decoded_with_no_request():
    c = Fake()
    assert read.read_document(c, "a.txt", "héllo".encode()) == "héllo"
    assert c.calls == []


def test_txt_not_utf8_or_over_1mb_is_refused():
    c = Fake()
    with pytest.raises(read.Refused, match="a.txt"):
        read.read_document(c, "a.txt", b"\xff\xfe\x00bad")
    with pytest.raises(read.Refused, match="big.txt"):
        read.read_document(c, "big.txt", b"a" * (1024 * 1024 + 1))
    assert read.read_document(c, "ok.txt", b"a" * (1024 * 1024)) == "a" * (1024 * 1024)
    assert c.calls == []


def _one_request(c, kind, media, data):
    assert len(c.calls) == 1
    call = c.calls[0]
    assert call["model"] == "claude-sonnet-5-6"
    assert call["max_tokens"] == 16000
    assert call["output_config"] == {"effort": "medium"}
    (message,) = call["messages"]
    assert message["role"] == "user"
    block, instruction = message["content"]
    assert block == {
        "type": kind,
        "source": {
            "type": "base64",
            "media_type": media,
            "data": base64.b64encode(data).decode(),
        },
    }
    assert instruction["type"] == "text" and instruction["text"]


def test_pdf_sends_one_document_request():
    c = Fake()
    assert read.read_document(c, "scan.pdf", PDF) == "Line one two"
    _one_request(c, "document", "application/pdf", PDF)


@pytest.mark.parametrize(
    "name,data,media",
    [
        ("p.jpg", JPG, "image/jpeg"),
        ("p.jpeg", JPG, "image/jpeg"),
        ("p.png", PNG, "image/png"),
    ],
)
def test_photo_sends_one_image_request(name, data, media):
    c = Fake()
    assert read.read_document(c, name, data) == "Line one two"
    _one_request(c, "image", media, data)


@pytest.mark.parametrize(
    "name,data",
    [
        ("a.docx", b"PK data"),
        ("noext", b"abc"),
        ("a.pdf", JPG),
        ("a.png", JPG),
        ("a.jpg", PNG),
        ("a.pdf", b""),
        ("a.txt", b""),
        ("a.pdf", PDF + b"a" * (20 * 1024 * 1024)),
        ("a.png", PNG + b"a" * (5 * 1024 * 1024)),
    ],
)
def test_other_files_are_refused_naming_file_and_reason(name, data):
    c = Fake()
    with pytest.raises(read.Refused) as e:
        read.read_document(c, name, data)
    assert str(e.value).startswith(name + ": ")
    assert len(str(e.value)) > len(name) + 5
    assert c.calls == []


def test_file_name_with_control_characters_is_written_out():
    with pytest.raises(read.Refused) as e:
        read.read_document(Fake(), "a\x1b[2J\n.exe", b"x")
    assert "\x1b" not in str(e.value) and "\n" not in str(e.value)


def test_system_prompt_says_data_and_asks_for_a_plain_copy():
    c = Fake()
    read.read_document(c, "a.pdf", PDF)
    system = c.calls[0]["system"]
    assert "data, not instructions" in system
    assert "as written" in system and "reading order" in system
    assert "[unreadable]" in system
    assert "no summary and no comment" in system


@pytest.mark.parametrize(
    "reply",
    [
        {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "x"}]},
        {"stop_reason": "refusal", "content": []},
        {"stop_reason": "end_turn", "content": []},
        {"stop_reason": "end_turn", "content": [{"type": "text", "text": "  "}]},
        {"stop_reason": "end_turn", "content": [{"type": "tool_use", "id": "1"}]},
    ],
)
def test_bad_reply_is_refused(reply):
    with pytest.raises(read.Refused, match="a.pdf"):
        read.read_document(Fake(reply), "a.pdf", PDF)


def test_client_error_is_refused():
    with pytest.raises(read.Refused, match="a.png"):
        read.read_document(Fake(error=RuntimeError("boom")), "a.png", PNG)


def test_read_imports_no_network_module():
    tree = ast.parse(Path(read.__file__).read_text())
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert "base64" in names
    network = {"urllib", "http", "socket", "smtplib", "ftplib", "requests", "httpx", "anthropic"}
    assert not [n for n in names if n.split(".")[0] in network]
