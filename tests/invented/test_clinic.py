import base64
import io
import json
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ehr"))
from fake_server import RecordServer

from denial_appeals.draft import write
from denial_appeals.ehr.fhir import Ehr, NoMatch
from denial_appeals.era import parse as era_parse
from denial_appeals.era.triage import triage
from denial_appeals.facts import extract
from denial_appeals.invented import __main__ as cli
from denial_appeals.invented import clinic, lists, load
from denial_appeals.letters import fields
from denial_appeals.letters.fields import read_date
from denial_appeals.queue.db import Queue
from denial_appeals.web import settings
from denial_appeals.work import __main__ as work

DAY = clinic.BASE_DAY
KINDS = (
    "step_therapy",
    "no_prior_authorization",
    "dose_over_limit",
    "not_on_formulary",
    "diagnosis_not_covered",
    "notes_do_not_support",
    "staff_only",
    "paid",
)
AGENT_KINDS = KINDS[:6]
SSN = re.compile(r"(?<!\d)\d{3}-?\d{2}-?\d{4}(?!\d)")


def make(out: Path, claims: int, seed: int | None = None) -> None:
    args = ["--claims", str(claims), "--out", str(out)]
    if seed is not None:
        args += ["--seed", str(seed)]
    assert cli.main(args) == 0


def tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def rows(root: Path) -> list[dict]:
    lines = (root / "kinds.csv").read_text().splitlines()
    head = lines[0].split(",")
    return [dict(zip(head, line.split(","), strict=True)) for line in lines[1:]]


def read_letter(text: str) -> dict:
    found = {}
    for line in text.splitlines():
        for key in ("Member", "Member ID", "Birth date", "Claim number", "Date of this letter"):
            if line.startswith(key + ": "):
                found[key] = line[len(key) + 2 :]
    return found


def all_claims(root: Path):
    claims = []
    for path in sorted((root / "835").glob("*.835")):
        claims.extend(era_parse.parse(path.read_bytes()))
    return claims


def notes_of(root: Path) -> list[str]:
    texts = []
    for path in sorted((root / "fhir").glob("bundle-*.json")):
        for entry in json.loads(path.read_text())["entry"]:
            resource = entry["resource"]
            if resource["resourceType"] == "DocumentReference":
                data = resource["content"][0]["attachment"]["data"]
                texts.append(base64.b64decode(data).decode())
    return texts


@pytest.fixture(scope="module")
def big(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("big") / "clinic"
    make(root, 500, seed=11)
    return root


# --- criterion 1 --------------------------------------------------------------


def test_same_seed_same_bytes_and_a_big_clinic_has_every_kind(tmp_path, big):
    make(tmp_path / "a", 40, seed=5)
    make(tmp_path / "b", 40, seed=5)
    make(tmp_path / "c", 40, seed=6)
    assert tree(tmp_path / "a") == tree(tmp_path / "b")
    assert tree(tmp_path / "a") != tree(tmp_path / "c")
    assert {"kinds.csv"} <= set(tree(tmp_path / "a"))

    claims = all_claims(big)  # every file is accepted by era.parse
    listed = rows(big)
    assert len(claims) == len(listed) == 500
    assert {r["kind"] for r in listed} == set(KINDS)
    by_number = {r["claim_number"]: r for r in listed}
    assert len(by_number) == 500
    paid = [c for c in claims if c.paid_cents > 0]
    assert paid and all(triage(c) is None for c in paid)
    routes = set()
    for claim in claims:
        row = by_number[claim.payer_claim_number]
        denial = triage(claim)
        if row["kind"] == "paid":
            assert denial is None and row["route"] == "none"
            continue
        assert denial is not None
        routes.add(denial.route)
        assert denial.route == row["route"]
        assert (denial.route == "agent") == (row["kind"] in AGENT_KINDS)
    assert routes == {"agent", "staff"}

    letters = {p.name: p.read_text() for p in (big / "letters").glob("*.txt")}
    agent = [c for c in claims if triage(c) and triage(c).route == "agent"]
    missing = [c for c in agent if by_number[c.payer_claim_number]["variant"] == "no_letter"]
    assert missing and 0.05 <= len(missing) / len(agent) <= 0.15
    assert len(letters) == len(agent) - len(missing)
    for claim in agent:
        letter = [t for t in letters.values() if f"Claim number: {claim.payer_claim_number}\n" in t]
        if claim in missing:
            assert letter == []
            continue
        assert len(letter) == 1
        last, first = claim.member_name.split(", ")
        assert read_letter(letter[0])["Member"] == f"{first} {last}"


# --- criterion 2 --------------------------------------------------------------


def test_everything_says_invented_and_comes_from_plainly_invented_lists(big):
    assert "Drug Zeta" in lists.DRUGS and "Invented Health Plan" in lists.PLANS
    texts = {p.name: p.read_text() for p in (big / "letters").glob("*.txt")}
    notes = notes_of(big)
    assert len(texts) > 100 and len(notes) > 300
    for text in [*texts.values(), *notes]:
        assert "INVENTED EXAMPLE" in text
    for text in texts.values():
        lines = text.splitlines()
        facts = read_letter(text)
        given, family = facts["Member"].split(" ")
        assert given in lists.GIVEN_NAMES and family in lists.FAMILY_NAMES
        assert lines[1] in lists.PLANS
        assert re.search(r"We denied (Drug \w+)\.", text).group(1) in lists.DRUGS
    for note in notes:
        assert re.search(r"Clinic: (.+)", note).group(1) in lists.CLINICS
    ids = set()
    for claim in all_claims(big):
        assert claim.payer in lists.PLANS
        ids.add(claim.member_id)
    for text in [*texts.values(), *notes]:
        ids.update(read_letter(text).get("Member ID", "").split())
    assert len(ids) > 400
    for member_id in ids:
        assert not SSN.fullmatch(member_id) and not member_id.isdigit()
    kinds = (big / "kinds.csv").read_text()
    assert not any(SSN.search(text) for text in [*texts.values(), *notes, kinds])
    assert SSN.search("member 123-45-6789") and SSN.search("id 123456789")  # the pattern can fail


# --- criterion 3 --------------------------------------------------------------


@pytest.fixture
def server():
    made = RecordServer()
    yield made
    made.close()


def test_load_puts_the_records_where_find_and_documents_bring_the_right_notes(big, server, capsys):
    assert cli.main(["--load", str(big / "fhir"), "--to", server.base]) == 0
    said = capsys.readouterr().out
    bundles = len(list((big / "fhir").glob("bundle-*.json")))
    assert f"Loaded {bundles} bundles ({len(server.resources)} records)" in said

    ehr = Ehr(server.base, None)
    by_number = {r["claim_number"]: r for r in rows(big)}
    seen = {"": 0, "twin_patients": 0, "patient_not_in_records": 0, "no_deadline": 0}
    for path in sorted((big / "letters").glob("*.txt")):
        text = path.read_text()
        facts = read_letter(text)
        variant = by_number[facts["Claim number"]]["variant"]
        birth = read_date(facts["Birth date"])
        if all(count >= (8 if kind == "" else 2) for kind, count in seen.items()):
            break  # every case seen enough: each search costs a request
        seen[variant] += 1
        has_deadline = "You may appeal within" in text
        assert has_deadline == (variant != "no_deadline")
        if variant in ("twin_patients", "patient_not_in_records"):
            assert "Member ID" not in facts or variant == "patient_not_in_records"
            with pytest.raises(NoMatch) as why:
                ehr.find(facts["Member"], facts.get("Member ID"), birth)
            if variant == "twin_patients":
                assert "More than one patient has this name and birth date" in str(why.value)
                same = [
                    r
                    for (kind, _), r in server.resources.items()
                    if kind == "Patient"
                    and r["birthDate"] == birth.isoformat()
                    and r["name"][0]["family"] == facts["Member"].split(" ")[1]
                    and r["name"][0]["given"][0] == facts["Member"].split(" ")[0]
                ]
                assert len(same) == 2
            else:
                assert not [
                    r
                    for (kind, _), r in server.resources.items()
                    if kind == "Patient" and r["identifier"][0]["value"] == facts["Member ID"]
                ]
            continue
        patient = ehr.find(facts["Member"], facts["Member ID"], birth)
        assert patient.birth_date == birth
        texts = ehr.documents(patient, DAY).texts
        notes = [t for n, t in texts.items() if n.startswith("ehr_note_")]
        assert notes and "ehr_conditions.txt" in texts and "ehr_medications.txt" in texts
        for note in notes:
            assert f"Patient: {facts['Member']}\n" in note
    assert all(count >= 1 for count in seen.values()), seen


# --- criterion 4 --------------------------------------------------------------


def reply(data):
    block = NS(type="text", text=json.dumps(data))
    return NS(
        stop_reason="end_turn", content=[block], usage=NS(input_tokens=1000, output_tokens=100)
    )


class Model:
    """Answers each kind of request from the text it is given, and reaches no network."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.messages = NS(create=self.create)

    def create(self, **request):
        content = str(request["messages"][0]["content"])
        system = request["system"]
        with self.lock:
            self.calls.append(system)
        if system == fields.SYSTEM:
            return reply(self.fields(content))
        if system == extract.SYSTEM:
            return reply(self.extract(content))
        if system == write.SYSTEM:
            name = re.search(r'<document id="(letter-[^"]+)">', content).group(1)
            return reply(
                {
                    "claims": [
                        {
                            "text": "The plan denied the drug.",
                            "document_id": name,
                            "quote": self.reason(content),
                        }
                    ],
                    "missing_documents": [],
                    "recommended_documents": [],
                }
            )
        raise AssertionError("an unknown request")

    @staticmethod
    def reason(text):
        return re.search(r"We denied [^.]*\. (.*?) You owe", text).group(1)

    def fields(self, content):
        def one(pattern):
            found = re.search(pattern, content)
            return found.group(1) if found else None

        terms = []
        if "within 180 days of the date of this letter" in content:
            terms = [
                {
                    "quote": "within 180 days of the date of this letter",
                    "kind": "standard",
                    "starts": "letter_date",
                }
            ]
        return {
            "is_denial": "We denied" in content,
            "member_name": one(r"Member: (.+)"),
            "member_id": one(r"Member ID: (.+)"),
            "plan_name": one(r"INVENTED EXAMPLE[^\n]*\n(.+)"),
            "claim_number": one(r"Claim number: (.+)"),
            "service": one(r"We denied ([^.]*)\."),
            "denial_reason": self.reason(content),
            "birth_date": one(r"Birth date: (.+)"),
            "letter_date": one(r"Date of this letter: (.+)"),
            "amount_cents": one(r"You owe (\$[\d,.]+)\."),
            "terms": terms,
        }

    def extract(self, content):
        tried = re.findall(r"Drug \w+ was tried[^.]*\.", content)
        # A thin note gives a low chance at every age.
        thin = [] if tried else ["Routine visit.", "Nothing new", "to report."]
        return {
            "requested_service": re.search(r"We denied ([^.]*)\.", content).group(1),
            "diagnosis": re.search(r"Condition (?:Sigma|Tau|Upsilon|Phi)", content).group(0),
            "history": thin,
            "prior_treatments": list(dict.fromkeys(tried)),
            "plan_denial_reason": self.reason(content),
        }


def test_the_work_program_takes_sixty_claims_to_the_end(tmp_path, monkeypatch, server):
    root = tmp_path / "clinic"
    make(root, 60, seed=3)
    assert cli.main(["--load", str(root / "fhir"), "--to", server.base]) == 0
    home = tmp_path / "home"
    monkeypatch.setenv("DENIAL_APPEALS_HOME", str(home))
    settings.set_api_key(home, "sk-" + "invented-test-key")
    sender = {"sender_name": "Dr Invented", "sender_role": "Physician", "clinic_name": "Clinic"}
    settings.set_sender(home, sender)
    settings.set_queue_settings(home, {"ehr_url": server.base, "daily_limit_usd": 1000})
    for name in ("835", "letters"):
        (home / "inbox" / name).mkdir(parents=True)
        for path in (root / name).iterdir():
            (home / "inbox" / name / path.name).write_bytes(path.read_bytes())
    model = Model()
    for _ in range(8):  # one stage of an item for each run, and the files taken in the first
        out = io.StringIO()
        code = work.main(["--once"], client=model, sleep=lambda s: None, today=lambda: DAY, out=out)
        assert code == 0, out.getvalue()

    queue = Queue(home)
    counts = queue.counts()
    end = ("review", "not_advised", "needs_person", "staff", "waiting_letter")
    for state in end:
        assert counts.get(state, 0) >= 1, counts
    closed = queue.in_state("closed", 1000)
    assert all(item.note.startswith("Joined with") for item in closed)
    assert {s for s, n in counts.items() if n} - {"closed"} == set(end), counts
    assert counts["closed"] == len(closed) > 0

    listed = rows(root)
    variants = [r["variant"] for r in listed]
    assert counts["staff"] == sum(r["kind"] == "staff_only" for r in listed)
    assert counts["waiting_letter"] == variants.count("no_letter")
    assert counts["needs_person"] == variants.count("twin_patients") + variants.count(
        "patient_not_in_records"
    )
    assert counts["not_advised"] == sum(r["kind"] == "notes_do_not_support" for r in listed)
    assert all(i.probability < 0.5 for i in queue.in_state("not_advised", 1000))
    assert all(i.probability >= 0.5 for i in queue.in_state("review", 1000))
    agent = sum(r["route"] == "agent" for r in listed)
    assert (
        counts["review"]
        == agent - counts["waiting_letter"] - counts["needs_person"] - counts["not_advised"]
    )
    assert len(closed) == agent - variants.count("no_letter")  # each letter joined its 835 item


# --- criterion 5 --------------------------------------------------------------


def test_bundles_are_transactions_of_puts_with_ids_that_are_not_only_digits(big):
    paths = sorted((big / "fhir").glob("bundle-*.json"))
    assert len(paths) > 5
    for path in paths:
        bundle = json.loads(path.read_text())
        assert bundle["type"] == "transaction"
        assert 1 <= len(bundle["entry"]) <= 100
        for entry in bundle["entry"]:
            resource = entry["resource"]
            assert entry["request"]["method"] == "PUT"
            assert entry["request"]["url"] == f"{resource['resourceType']}/{resource['id']}"
            assert not resource["id"].isdigit() and re.search(r"[a-z]", resource["id"])
    assert max(len(json.loads(p.read_text())["entry"]) for p in paths) > 90  # filled, not one each


def test_load_goes_only_to_test_hosts_and_says_how_many(big, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(load, "_post", lambda url, body: sent.append(url) or 200)
    monkeypatch.setattr(load, "_ready", lambda base: True)
    folder = str(big / "fhir")
    for url in (
        "https://fhir.example.org/r4",
        "http://10.0.0.5:8080/fhir",
        "http://127.0.0.1.example.org/fhir",
        "http://localhost.example.org/fhir",
        "http://ehr.example.org/fhir",
        "https://127.0.0.1/fhir/?x=1",
        "ftp://localhost/fhir",
    ):
        assert cli.main(["--load", folder, "--to", url]) == 1, url
    assert sent == []
    assert "127.0.0.1, localhost or the host ehr" in capsys.readouterr().err
    count = len(list((big / "fhir").glob("bundle-*.json")))
    for url in (
        "http://127.0.0.1:8080/fhir",
        "http://localhost:8080/fhir/",
        "http://ehr:8080/fhir",
    ):
        sent.clear()
        assert cli.main(["--load", folder, "--to", url]) == 0
        assert len(sent) == count and set(sent) == {url.rstrip("/")}
        assert re.search(rf"Loaded {count} bundles \(\d+ records\)", capsys.readouterr().out)


def test_load_sends_nothing_when_a_bundle_is_not_a_transaction_of_puts(tmp_path, big, monkeypatch):
    sent = []
    monkeypatch.setattr(load, "_post", lambda url, body: sent.append(url) or 200)
    folder = tmp_path / "fhir"
    folder.mkdir()
    good = json.loads(next((big / "fhir").glob("bundle-*.json")).read_text())
    (folder / "bundle-00001.json").write_text(json.dumps(good))
    bad = json.loads(json.dumps(good))
    bad["entry"][0]["request"]["method"] = "POST"
    (folder / "bundle-00002.json").write_text(json.dumps(bad))
    assert cli.main(["--load", str(folder), "--to", "http://127.0.0.1:1/fhir"]) == 1
    assert sent == []


def test_load_says_how_far_it_got_when_the_record_system_refuses(big, server, capsys):
    server.fail_with = 500
    assert cli.main(["--load", str(big / "fhir"), "--to", server.base]) == 1
    assert "with status 500. 0 of" in capsys.readouterr().err
    assert server.resources == {}


def test_load_waits_for_a_record_system_that_is_still_starting(big, server, monkeypatch, capsys):
    # The README runs `--load` right after `docker compose up`: the server answers 503 at first.
    server.starting = 3
    naps = []
    monkeypatch.setattr(load.time, "sleep", naps.append)
    assert cli.main(["--load", str(big / "fhir"), "--to", server.base]) == 0
    said = capsys.readouterr().out
    assert said.count("Waiting for the record system") == 1
    assert "Loaded " in said
    assert naps == [load.READY_POLL_SECONDS] * 3
    assert server.metadata_looks == 4
    assert server.resources and server.posts


def test_load_stops_waiting_at_its_limit_and_sends_nothing(big, server, capsys):
    server.starting = 10**6  # it never starts
    now = [0.0]

    def nap(seconds):
        now[0] += seconds

    with pytest.raises(load.LoadRefused) as why:
        load.load(big / "fhir", server.base, sleep=nap, clock=lambda: now[0])
    assert f"did not answer at {server.base} in {load.READY_WAIT_SECONDS} seconds" in str(why.value)
    assert now[0] >= load.READY_WAIT_SECONDS
    assert server.metadata_looks == load.READY_WAIT_SECONDS // load.READY_POLL_SECONDS + 1
    assert server.posts == [] and server.resources == {}


# --- the folder: nothing half written --------------------------------------------


def test_a_folder_that_is_not_empty_is_refused_and_a_stop_leaves_nothing(
    tmp_path, monkeypatch, capsys
):
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "mine.txt").write_text("keep")
    assert cli.main(["--claims", "5", "--out", str(taken)]) == 1
    assert "not empty" in capsys.readouterr().err
    assert [p.name for p in taken.iterdir()] == ["mine.txt"]

    empty = tmp_path / "empty"
    empty.mkdir()
    make(empty, 5)
    assert (empty / "kinds.csv").is_file()

    def stop(*args):
        raise OSError("disk full")

    monkeypatch.setattr(clinic.os, "replace", stop)
    with pytest.raises(OSError):
        clinic.write_clinic(tmp_path / "fresh", 5, 1)
    assert not (tmp_path / "fresh").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["empty", "taken"]
    for claims in (0, clinic.MAX_CLAIMS + 1):
        assert cli.main(["--claims", str(claims), "--out", str(tmp_path / "none")]) == 1
    assert not (tmp_path / "none").exists()
