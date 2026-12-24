import re
from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"

COMMANDS = [
    "denial_appeals.data.download",
    "denial_appeals.data.split",
    "denial_appeals.facts.extract",
    "denial_appeals.eval.leak_probe",
    "denial_appeals.agent.judge",
    "denial_appeals.eval.score",
]


def section() -> str:
    text = README.read_text(encoding="utf-8")
    m = re.search(r"^## Run the measurement\n(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE)
    assert m is not None
    return m.group(1)


def named_section(heading: str) -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index(f"\n{heading}\n") + 1
    rest = text[start + len(heading) + 1 :]
    end = rest.find("\n## ")
    return rest if end < 0 else rest[:end]


def test_commands_come_in_order():
    body = section()
    at = [body.find(c) for c in COMMANDS]
    assert all(i >= 0 for i in at)
    assert at == sorted(at)


def test_section_states_cost_tuning_and_data_rules():
    body = " ".join(section().split()).lower()
    assert "extract and judge call the claude api and cost money" in body
    assert "tuned on 2024 only" in body
    assert "held-out cases are run once" in body
    assert "`data/` is never committed" in body


def test_docker_section_gives_the_commands_and_the_limit():
    text = named_section("## Docker")
    assert "docker build -t denial-appeals ." in text
    assert "docker run --rm --network none denial-appeals" in text
    assert "invented" in text
    assert "not a result of the agent" in text


def test_clinic_staff_section_gives_plain_steps():
    text = named_section("## For clinic staff")
    flat = " ".join(text.split())
    assert "Install Docker Desktop" in flat
    assert "double-click `start.bat`" in flat
    assert "`sh start.sh`" in flat
    assert "Open Settings in the app and paste the API key" in flat
    assert "`denial-appeals-data`" in flat
    assert "sent to the Anthropic API" in flat
    assert "real patient information" in flat
    assert "agreement with Anthropic" in flat


def test_demo_section_gives_the_command_and_says_no_key():
    text = named_section("## Demo")
    flat = " ".join(text.split())
    cmd = "docker run --rm -p 8000:8000 denial-appeals python -m denial_appeals.web --demo --host 0.0.0.0"
    assert cmd in flat
    assert "needs no key" in flat
    assert "only invented cases" in flat


def test_draft_section_names_the_commands_and_the_rules():
    text = named_section("## Draft and approve an appeal")
    assert "denial_appeals.draft.write" in text
    assert "denial_appeals.approval.cli" in text
    assert "Nothing is submitted" in text
    assert "must be approved again" in " ".join(text.split())
    assert "no real patient's documents" in text.lower()


def test_clinic_staff_section_names_the_two_folders_the_worker_and_the_limit():
    flat = " ".join(named_section("## For clinic staff").split())
    assert "`denial-appeals-data/inbox/835`" in flat
    assert "`denial-appeals-data/inbox/letters`" in flat
    assert "remittance files (835)" in flat and "denial letters" in flat
    assert "The worker starts with the app and prepares the items" in flat
    assert "The daily limit in Settings is the most the worker spends on the Claude API" in flat
    assert "preparing waits until the next day and nothing is lost" in flat
    assert "Do not add real patient information" in flat
    assert "A person must confirm with Anthropic what that agreement covers" in flat


def test_invented_clinic_section_gives_the_commands_in_order_and_the_cost():
    text = named_section("## Try it with an invented clinic")
    order = [
        "denial_appeals.invented --claims 60 --out invented-clinic",
        "docker compose -f compose.yaml -f compose.clinic.yaml up -d --build",
        "denial_appeals.invented --load invented-clinic/fhir --to http://127.0.0.1:8080/fhir",
        "cp invented-clinic/835/* denial-appeals-data/inbox/835/",
        "cp invented-clinic/letters/* denial-appeals-data/inbox/letters/",
    ]
    at = [text.find(c) for c in order]
    assert all(i >= 0 for i in at), at
    assert at == sorted(at)
    flat = " ".join(text.split())
    assert "Preparing calls the Claude API and costs money" in flat
    assert "Everything in this section is invented" in flat
    assert "`http://ehr:8080/fhir`" in flat
    assert "Never load a real patient" in flat


def test_license_section_names_the_license_and_the_file_holds_it():
    assert "[PolyForm Noncommercial 1.0.0](LICENSE.md)" in named_section("## License")
    text = (README.parent / "LICENSE.md").read_text(encoding="utf-8")
    assert text.startswith("Required Notice: Copyright 2026 ikeramado")
    assert "# PolyForm Noncommercial License 1.0.0" in text
    assert "Any noncommercial purpose is a permitted purpose." in text
