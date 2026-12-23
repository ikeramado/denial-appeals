import base64
from datetime import date

import pytest
from fake_server import FakeFhir, bundle

from denial_appeals.ehr import fhir
from denial_appeals.ehr.fhir import Ehr, EhrFailed, NoMatch, check_base_url

TODAY = date(2026, 12, 22)
TOKEN = "tok" + "en-secret-" + "xyz"


def b64(text: str | bytes) -> str:
    raw = text.encode() if isinstance(text, str) else text
    return base64.b64encode(raw).decode()


def patient(pid="p1", family="García", given="María", birth="1980-05-17"):
    return {
        "resourceType": "Patient",
        "id": pid,
        "name": [{"family": family, "given": [given]}],
        "birthDate": birth,
    }


@pytest.fixture
def server():
    made = []

    def make(respond=None):
        fake = FakeFhir(respond)
        made.append(fake)
        return fake

    yield make
    for fake in made:
        fake.close()


def ehr_for(fake, token=TOKEN):
    return Ehr(fake.base, token)


# ---- criterion 1: find ------------------------------------------------------


def patient_server(server, by_id=(), by_name=()):
    def respond(path, params):
        assert path == "/fhir/Patient"
        if "identifier" in params:
            return 200, bundle(by_id)
        return 200, bundle(by_name)

    return server(respond)


def test_find_by_member_id_returns_the_one_patient(server):
    fake = patient_server(server, by_id=[patient()])
    found = ehr_for(fake).find("Maria Garcia", "M123", date(1980, 5, 17))
    assert (found.id, found.birth_date) == ("p1", date(1980, 5, 17))
    assert [e["query"] for e in fake.log] == ["identifier=M123"]


def test_find_member_id_accepts_other_case_accents_and_comma_form(server):
    fake = patient_server(server, by_id=[patient(family="GARCÍA")])
    assert ehr_for(fake).find("garcia, maria", "M123", None).id == "p1"


def test_find_member_id_with_other_last_name_stops_there(server):
    fake = patient_server(server, by_id=[patient(family="Lopez")], by_name=[patient()])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", "M123", date(1980, 5, 17))
    assert len(fake.log) == 1
    assert "Lopez" not in str(raised.value) and "p1" not in str(raised.value)
    assert "last name" in str(raised.value)


@pytest.mark.parametrize("record", [patient(given="Pedro"), patient(given="")])
def test_find_member_id_shared_by_a_family_needs_the_first_name_to_agree(server, record):
    # The letter is the daughter's and gives no birth date; only the father is in the records.
    fake = patient_server(server, by_id=[record], by_name=[patient()])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", "M123", None)
    assert len(fake.log) == 1
    assert "first name" in str(raised.value)
    assert "Pedro" not in str(raised.value)


def test_find_member_id_with_only_a_last_name_matches_on_last_name_and_birth_date(server):
    fake = patient_server(server, by_id=[patient()])
    found = ehr_for(fake).find("Garcia,", "M123", date(1980, 5, 17))
    assert found.id == "p1"


def test_find_member_id_with_only_a_last_name_still_checks_the_birth_date(server):
    fake = patient_server(server, by_id=[patient(birth="1981-05-17")])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Garcia,", "M123", date(1980, 5, 17))
    assert "birth date" in str(raised.value)


def test_find_with_only_a_last_name_needs_a_birth_date_on_both_sides(server):
    fake = patient_server(server, by_id=[patient()])
    with pytest.raises(NoMatch, match="first name"):
        ehr_for(fake).find("Garcia,", "M123", None)
    fake = patient_server(server, by_id=[patient(birth=None)])
    with pytest.raises(NoMatch, match="first name"):
        ehr_for(fake).find("Garcia,", "M123", date(1980, 5, 17))


BORN = date(1980, 5, 17)


def family_server(server, *people):
    """Answers a family search as a FHIR server does: by the start of the family name."""

    def respond(path, params):
        asked = params.get("family", [""])[0].lower()
        return 200, bundle([p for p in people if p["name"][0]["family"].lower().startswith(asked)])

    return server(respond)


def test_find_compares_a_last_name_of_two_words_whole(server):
    other = patient("other", family="Garcia", given="Ana")
    real = patient("real", family="Lopez Garcia", given="Ana Maria")
    name = "Ana Maria Lopez Garcia"
    with pytest.raises(NoMatch):
        ehr_for(family_server(server, other)).find(name, None, BORN)
    assert ehr_for(family_server(server, other, real)).find(name, None, BORN).id == "real"
    hyphen = patient("hyphen", family="Lopez-Garcia", given="Ana Maria")
    assert (
        ehr_for(family_server(server, hyphen, other)).find("Lopez-Garcia, Ana", None, BORN).id
        == "hyphen"
    )
    by_id = patient_server(server, by_id=[other])
    with pytest.raises(NoMatch):
        ehr_for(by_id).find(name, "M123", BORN)


def test_find_searches_no_more_name_readings_than_the_limit(server):
    fake = family_server(server, patient())
    name = " ".join(["Ana"] * (fhir.MAX_NAME_READINGS + 1)) + " Garcia"  # one reading too many
    with pytest.raises(NoMatch, match="too long"):
        ehr_for(fake).find(name, None, BORN)
    assert fake.log == []
    ok = " ".join(["Ana"] * fhir.MAX_NAME_READINGS) + " Garcia"  # exactly the limit
    with pytest.raises(NoMatch):
        ehr_for(fake).find(ok, None, BORN)
    assert len(fake.log) == fhir.MAX_NAME_READINGS


@pytest.mark.parametrize(
    ("given", "name", "agrees"),
    [
        ("Maria", "Maria Q. Garcia", True),
        ("Maria Quinn", "Maria Q Garcia", True),
        ("Maria Quinn", "Maria Garcia", True),
        ("Maria Rosa", "Maria Q Garcia", False),
        ("Maria", "Maria Elena Garcia", False),
    ],
)
def test_find_compares_the_middle_names(server, given, name, agrees):
    fake = patient_server(server, by_id=[patient(given=given)])
    if agrees:
        assert ehr_for(fake).find(name, "M123", None).id == "p1"
    else:
        with pytest.raises(NoMatch):
            ehr_for(fake).find(name, "M123", None)


def test_find_refuses_when_not_every_patient_could_be_read(server):
    def respond(path, params):
        number = int(params.get("page", ["1"])[0])
        return 200, bundle(
            [patient()] if number == 1 else [], next_url=f"Patient?page={number + 1}"
        )

    with pytest.raises(NoMatch, match="more patients"):
        ehr_for(server(respond)).find("Maria Garcia", None, BORN)


def test_find_member_id_with_other_birth_date_stops_there(server):
    fake = patient_server(server, by_id=[patient(birth="1981-05-17")], by_name=[patient()])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", "M123", date(1980, 5, 17))
    assert len(fake.log) == 1
    assert "1981" not in str(raised.value)
    assert "birth date" in str(raised.value)


def test_find_member_id_with_several_patients_stops_there(server):
    fake = patient_server(server, by_id=[patient("a"), patient("b")], by_name=[patient()])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", "M123", date(1980, 5, 17))
    assert len(fake.log) == 1
    assert "more than one" in str(raised.value)


def test_find_falls_back_to_name_and_birth_date_when_the_id_finds_nobody(server):
    fake = patient_server(server, by_name=[patient()])
    found = ehr_for(fake).find("María Garcia", "M123", date(1980, 5, 17))
    assert found.id == "p1"
    assert [e["query"] for e in fake.log] == [
        "identifier=M123",
        "family=Garcia&birthdate=1980-05-17",
    ]


def test_find_without_member_id_searches_by_name_and_birth_date(server):
    fake = patient_server(server, by_name=[patient()])
    assert ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17)).id == "p1"
    assert len(fake.log) == 1


def test_find_by_name_needs_the_first_name_to_agree(server):
    fake = patient_server(server, by_name=[patient(given="Pedro")])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    assert "Pedro" not in str(raised.value)


def test_find_by_name_refuses_another_last_name_or_birth_date(server):
    fake = patient_server(server, by_name=[patient(family="Lopez")])
    with pytest.raises(NoMatch):
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    fake = patient_server(server, by_name=[patient(birth="1979-01-01")])
    with pytest.raises(NoMatch):
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))


def test_find_refuses_nobody_and_two_people(server):
    fake = patient_server(server)
    with pytest.raises(NoMatch) as nobody:
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    fake = patient_server(server, by_name=[patient("a"), patient("b")])
    with pytest.raises(NoMatch) as two:
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    assert str(nobody.value) != str(two.value)
    assert "No patient" in str(nobody.value) and "More than one" in str(two.value)


def test_find_by_name_picks_the_one_that_agrees_among_those_the_search_gave(server):
    # A real search matches a family name by prefix and twins share a birth date.
    others = [patient("a", family="García-Lopez"), patient("b", given="Pedro")]
    fake = patient_server(server, by_name=others + [patient("c")])
    assert ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17)).id == "c"
    fake = patient_server(server, by_name=[patient("a", given="Pedro"), patient("b", given="Eva")])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    assert "first name" in str(raised.value)
    fake = patient_server(server, by_name=[patient("a"), patient("b")])
    with pytest.raises(NoMatch) as two:
        ehr_for(fake).find("Maria Garcia", None, date(1980, 5, 17))
    assert "More than one" in str(two.value)


def test_find_by_name_sends_the_last_name_as_the_member_gave_it(server):
    fake = patient_server(server, by_name=[patient()])
    assert ehr_for(fake).find("García, María", None, date(1980, 5, 17)).id == "p1"
    assert [e["query"] for e in fake.log] == ["family=Garc%C3%ADa&birthdate=1980-05-17"]


def test_find_refuses_when_there_is_neither_member_id_nor_birth_date(server):
    fake = patient_server(server, by_name=[patient()])
    with pytest.raises(NoMatch) as raised:
        ehr_for(fake).find("Maria Garcia", None, None)
    assert fake.log == []
    assert "member id" in str(raised.value)
    with pytest.raises(NoMatch):
        ehr_for(fake).find("Maria Garcia", "M123", None)
    assert len(fake.log) == 1


# ---- criterion 2: documents -------------------------------------------------


def note(nid, day, text="note", subject="p1", **extra):
    resource = {
        "resourceType": "DocumentReference",
        "id": nid,
        "status": "current",
        "date": f"{day}T10:00:00Z",
        "subject": {"reference": f"Patient/{subject}"},
        "content": [{"attachment": {"contentType": "text/plain", "data": b64(text)}}],
    }
    resource.update(extra)
    return resource


def docs_server(server, notes, conditions=(), medications=(), extra=None):
    def respond(path, params):
        if extra:
            answer = extra(path, params)
            if answer:
                return answer
        if path == "/fhir/DocumentReference":
            assert params["patient"] == ["p1"] and params["category"] == ["clinical-note"]
            return 200, bundle(notes)
        if path == "/fhir/Condition":
            return 200, bundle(conditions)
        if path == "/fhir/MedicationRequest":
            return 200, bundle(medications)
        return 404, {}

    return server(respond)


PATIENT = fhir.Patient("p1", "Maria Garcia", date(1980, 5, 17))


def test_documents_bring_ten_newest_notes_of_24_months_over_pages(server):
    days = [f"2026-12-{d:02d}" for d in range(1, 12)]
    first = [note(f"n{i}", day, f"text {day}") for i, day in enumerate(days[:5])]
    second = [note(f"m{i}", day, f"text {day}") for i, day in enumerate(days[5:])]
    second.append(note("same", "2026-12-11", "same day"))
    second.append(note("old", "2024-12-21", "too old"))
    second.append(note("edge", "2024-12-22", "edge of the window"))

    def extra(path, params):
        if path == "/fhir/DocumentReference":
            if params.get("page") == ["2"]:
                return 200, bundle(second)
            return 200, bundle(first, next_url="DocumentReference?page=2&patient=p1")
        return None

    fake = docs_server(server, [], extra=extra)
    out = ehr_for(fake).documents(PATIENT, TODAY)
    names = [n for n in out.texts if n.startswith("ehr_note_")]
    assert len(fake.log) == 4  # two note pages, conditions, medications
    assert names[0] == "ehr_note_2026-12-11_1.txt"
    assert names[1] == "ehr_note_2026-12-11_2.txt"
    assert len(names) == 10
    assert all(names[i][9:19] >= names[i + 1][9:19] for i in range(9))
    assert "ehr_note_2024-12-22_1.txt" not in names  # only ten, the newest
    assert out.texts["ehr_note_2026-12-11_2.txt"] == "same day"
    assert "ehr_note_2024-12-21_1.txt" not in out.texts
    assert not any("old" in s for s in out.skipped)


def test_documents_keep_a_note_on_the_edge_of_24_months(server):
    fake = docs_server(
        server, [note("edge", "2024-12-22", "edge"), note("old", "2024-12-21", "old")]
    )
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert list(out.texts) == ["ehr_note_2024-12-22_1.txt"]


def test_documents_write_conditions_and_medications_one_line_each(server):
    conditions = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "subject": {"reference": "Patient/p1"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"text": "Type 2\ndiabetes"},
            "onsetDateTime": "2020-03-04T00:00:00Z",
        },
        {
            "resourceType": "Condition",
            "id": "c2",
            "subject": {"reference": "Patient/p1"},
            "clinicalStatus": {"coding": [{"code": "resolved"}]},
            "code": {"coding": [{"display": "Asthma"}]},
            "recordedDate": "2019-01-02",
        },
    ]
    medications = [
        {
            "resourceType": "MedicationRequest",
            "id": "m1",
            "subject": {"reference": "Patient/p1"},
            "status": "active",
            "authoredOn": "2026-01-05",
            "medicationCodeableConcept": {"text": "Metformin 500 mg"},
            "dosageInstruction": [{"text": "twice daily"}],
        }
    ]
    fake = docs_server(server, [], conditions, medications)
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert out.texts["ehr_conditions.txt"] == (
        "2020-03-04 | active | Type 2 diabetes\n2019-01-02 | resolved | Asthma\n"
    )
    assert out.texts["ehr_medications.txt"] == (
        "2026-01-05 | active | Metformin 500 mg | twice daily\n"
    )


def test_documents_write_no_file_for_an_empty_list(server):
    fake = docs_server(server, [])
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert out.texts == {} and out.skipped == []
    assert len(fake.log) == 3


# ---- criterion 3: kinds of notes -------------------------------------------


def test_documents_decode_plain_and_turn_html_into_text(server):
    html = (
        "<html><head><style>p {color:red}</style><script>alert('x')</script></head>"
        "<body><h1>Visit</h1><p>Chest &amp; lungs <b>clear</b></p><p>Plan: rest</p>"
        "<script>steal()</script></body></html>"
    )
    html_note = note("h", "2026-12-02")
    html_note["content"] = [{"attachment": {"contentType": "text/html", "data": b64(html)}}]
    via_url = note("u", "2026-12-03")
    via_url["content"] = [{"attachment": {"contentType": "text/html", "url": "Binary/b1"}}]

    def extra(path, params):
        if path == "/fhir/Binary/b1":
            return 200, {
                "resourceType": "Binary",
                "contentType": "text/plain",
                "data": b64("from binary"),
            }
        return None

    fake = docs_server(
        server, [note("p", "2026-12-01", "plain text ñ"), html_note, via_url], extra=extra
    )
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert out.texts["ehr_note_2026-12-01_1.txt"] == "plain text ñ"
    text = out.texts["ehr_note_2026-12-02_1.txt"]
    assert text == "Visit\nChest & lungs clear\nPlan: rest"
    assert "<" not in text and "alert" not in text and "steal" not in text and "color" not in text
    assert out.texts["ehr_note_2026-12-03_1.txt"] == "from binary"
    binary_requests = [e for e in fake.log if e["path"] == "/fhir/Binary/b1"]
    assert len(binary_requests) == 1


def test_documents_leave_out_other_types_big_notes_and_errors(server):
    pdf = note("pdf", "2026-12-01")
    pdf["content"] = [{"attachment": {"contentType": "application/pdf", "data": b64(b"%PDF")}}]
    big = note("big", "2026-12-02", "x" * (1024 * 1024 + 1))
    exact = note("exact", "2026-12-03", "y" * (1024 * 1024))
    wrong = note("wrong", "2026-12-04", "entered by mistake", status="entered-in-error")
    good = note("good", "2026-12-05", "fine")
    fake = docs_server(server, [pdf, big, exact, wrong, good])
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert sorted(out.texts) == ["ehr_note_2026-12-03_1.txt", "ehr_note_2026-12-05_1.txt"]
    assert len(out.skipped) == 3
    assert any("pdf" in s and "DocumentReference/pdf" in s for s in out.skipped)
    assert any("DocumentReference/big" in s and "1 MB" in s for s in out.skipped)
    assert any("DocumentReference/wrong" in s and "error" in s for s in out.skipped)
    assert not any("by mistake" in s for s in out.skipped)


# ---- criterion 4: the token stays; GET only; other patients ----------------


def test_documents_never_follow_other_hosts_or_redirects(server):
    other = server(lambda path, params: (200, bundle([])))
    off_host = note("off", "2026-12-01")
    off_host["content"] = [
        {"attachment": {"contentType": "text/plain", "url": f"{other.base}/Binary/x"}}
    ]
    off_scheme = note("scheme", "2026-12-02")
    off_scheme["content"] = [
        {"attachment": {"contentType": "text/plain", "url": f"https://127.0.0.1:{other.port}/b"}}
    ]
    # Each of these differs from the record system in one thing only.
    only_scheme = note("only-scheme", "2026-12-02")
    only_host = note("only-host", "2026-12-02")
    good = note("good", "2026-12-03", "kept")
    stranger = note("stranger", "2026-12-04", "not hers", subject="p2")
    stranger_condition = {
        "resourceType": "Condition",
        "id": "cs",
        "subject": {"reference": "Patient/p2"},
        "code": {"text": "Not hers"},
    }
    own_condition = {
        "resourceType": "Condition",
        "id": "co",
        "subject": {"reference": "Patient/p1"},
        "code": {"text": "Hers"},
    }

    def extra(path, params):
        if path == "/fhir/DocumentReference":
            link = f"{other.base}/DocumentReference?page=2"
            for ref, start in ((only_scheme, "https://127.0.0.1"), (only_host, "http://localhost")):
                url = f"{start}:{fake.port}/fhir/Binary/x"
                ref["content"] = [{"attachment": {"contentType": "text/plain", "url": url}}]
            refs = [off_host, off_scheme, only_scheme, only_host, good, stranger]
            return 200, bundle(refs, next_url=link)
        return None

    fake = docs_server(server, [], [stranger_condition, own_condition], extra=extra)
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert other.log == []
    assert list(out.texts) == ["ehr_note_2026-12-03_1.txt", "ehr_conditions.txt"]
    assert out.texts["ehr_conditions.txt"].endswith("| Hers\n")
    assert "Not hers" not in out.texts["ehr_conditions.txt"]
    assert any("DocumentReference/off" in s for s in out.skipped)
    assert any("DocumentReference/scheme" in s for s in out.skipped)
    for name in ("only-scheme", "only-host"):
        assert any(f"DocumentReference/{name}: its address" in s for s in out.skipped)
    assert not any("Binary" in path for path in fake.paths())
    assert any("DocumentReference/stranger" in s and "another patient" in s for s in out.skipped)
    assert any("Condition/cs" in s for s in out.skipped)
    assert any("next page" in s for s in out.skipped)
    assert {e["method"] for e in fake.log} == {"GET"}
    assert {e["auth"] for e in fake.log} == {"Bearer " + TOKEN}


def test_a_redirect_is_not_followed_and_the_token_does_not_leave(server):
    other = server(lambda path, params: (200, {"resourceType": "Binary"}))
    via_url = note("u", "2026-12-03")
    via_url["content"] = [{"attachment": {"contentType": "text/plain", "url": "Binary/b1"}}]

    def extra(path, params):
        if path == "/fhir/Binary/b1":
            return 302, {}, {"Location": f"{other.base}/Binary/stolen"}
        return None

    fake = docs_server(server, [via_url], extra=extra)
    with pytest.raises(EhrFailed) as raised:
        ehr_for(fake).documents(PATIENT, TODAY)
    assert other.log == []
    assert TOKEN not in str(raised.value)
    assert {e["method"] for e in fake.log} == {"GET"}


def test_patient_search_does_not_follow_a_next_link_to_another_port(server):
    other = server(lambda path, params: (200, bundle([patient("evil")])))

    def respond(path, params):
        return 200, bundle([], next_url=f"{other.base}/Patient?page=2")

    fake = server(respond)
    with pytest.raises(NoMatch):
        ehr_for(fake).find("Maria Garcia", "M1", None)
    assert other.log == []


# ---- criterion 5: addresses, timeouts, page limit, failures ----------------


@pytest.mark.parametrize(
    "url",
    [
        "https://user@ehr.example.org/fhir",
        "https://user:pw@ehr.example.org/fhir",
        "https://:pw@ehr.example.org/fhir",
        "https://ehr.example.org/fhir?x=1",
        "https://ehr.example.org/fhir?",
        "https://ehr.example.org/fhir#top",
        "http://ehr.example.org/fhir",
        "ftp://ehr.example.org/fhir",
        "https:///fhir",
        "ehr.example.org/fhir",
        "",
    ],
)
def test_check_base_url_refuses(url):
    with pytest.raises(ValueError) as raised:
        check_base_url(url)
    assert "pw" not in str(raised.value) and "user" not in str(raised.value).replace(
        "user or a password", ""
    )
    with pytest.raises(ValueError):
        Ehr(url, None)


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://ehr.example.org/fhir/", "https://ehr.example.org/fhir"),
        ("https://ehr.example.org:8443/fhir", "https://ehr.example.org:8443/fhir"),
        ("http://127.0.0.1:8080/fhir/", "http://127.0.0.1:8080/fhir"),
        ("http://localhost/fhir", "http://localhost/fhir"),
        ("http://ehr:8080/fhir", "http://ehr:8080/fhir"),
    ],
)
def test_check_base_url_accepts(url, kept):
    assert check_base_url(url) == kept
    assert Ehr(url, None).base_url == kept


def test_every_request_has_a_timeout():
    seen = []

    def fetch(url, headers, timeout):
        seen.append(timeout)
        return 200, b'{"resourceType": "Bundle", "entry": []}'

    Ehr("https://ehr.example.org/fhir", None, fetch).documents(PATIENT, TODAY)
    assert len(seen) == 3
    assert all(isinstance(t, (int, float)) and 0 < t <= 60 for t in seen)


def test_a_real_timeout_raises_ehr_failed(server, monkeypatch):
    import time

    def slow(path, params):
        time.sleep(1.5)
        return 200, bundle([])

    fake = server(slow)
    monkeypatch.setattr(fhir, "TIMEOUT_SECONDS", 0.3)
    with pytest.raises(EhrFailed) as raised:
        ehr_for(fake).find("Maria Garcia", "M1", None)
    assert TOKEN not in str(raised.value) and "Garcia" not in str(raised.value)


def test_at_most_20_pages_of_one_search_are_read(server):
    def respond(path, params):
        if path == "/fhir/DocumentReference":
            number = int(params.get("page", ["1"])[0])
            return 200, bundle([], next_url=f"DocumentReference?page={number + 1}")
        return 200, bundle([])

    fake = server(respond)
    out = ehr_for(fake).documents(PATIENT, TODAY)
    assert fake.paths().count("/fhir/DocumentReference") == 20
    assert any("20 pages" in s for s in out.skipped)


@pytest.mark.parametrize("answer", ["error", "text", "list", "empty", "wrongtype", "notype"])
def test_a_bad_answer_raises_ehr_failed_without_secrets(server, answer):
    def respond(path, params):
        if answer == "error":
            return 500, {"issue": TOKEN + " Maria Garcia 1980-05-17"}
        if answer == "text":
            return 200, b"<html>Maria Garcia " + TOKEN.encode() + b"</html>"
        if answer == "list":
            return 200, b"[1, 2]"
        if answer == "empty":
            return 200, b""
        if answer == "notype":
            return 200, {"text": TOKEN}
        return 200, {"resourceType": "OperationOutcome", "text": TOKEN}

    fake = server(respond)
    for call in (
        lambda: ehr_for(fake).find("Maria Garcia", "M1", date(1980, 5, 17)),
        lambda: ehr_for(fake).documents(PATIENT, TODAY),
    ):
        with pytest.raises(EhrFailed) as raised:
            call()
        message = str(raised.value)
        assert message
        assert TOKEN not in message and "Garcia" not in message and "1980" not in message


def test_a_connection_that_fails_raises_ehr_failed():
    def fetch(url, headers, timeout):
        raise OSError("refused " + TOKEN)

    with pytest.raises(EhrFailed) as raised:
        Ehr("https://ehr.example.org/fhir", TOKEN, fetch).find("Maria Garcia", "M1", None)
    assert TOKEN not in str(raised.value)


def test_a_failure_in_a_later_search_returns_no_part_of_the_documents(server):
    def respond(path, params):
        if path == "/fhir/MedicationRequest":
            return 503, {}
        return 200, bundle([note("n", "2026-12-01")])

    fake = server(respond)
    with pytest.raises(EhrFailed):
        ehr_for(fake).documents(PATIENT, TODAY)
