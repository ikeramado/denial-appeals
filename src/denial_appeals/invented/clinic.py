"""Make an invented clinic: 835 files, denial letters and patient records that agree.

Everything is drawn from `lists.py` with a seeded generator and a fixed day, never from the
clock, so the same seed and day give the same bytes. The folder is built beside the target and
moved into place whole, so a stop leaves nothing half written for the app to take.

    DIR/835/*.835           remittance files, one payer each
    DIR/letters/*.txt       one denial letter for each denial of the agent's route, except some
    DIR/fhir/bundle-*.json  transactions of at most 100 entries, `PUT <type>/<id>`
    DIR/kinds.csv           what each claim is, by claim number
"""

import base64
import calendar
import csv
import io
import json
import os
import random
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from denial_appeals.invented import lists

BASE_DAY = date(2026, 12, 1)
MAX_CLAIMS = 100_000
CLAIMS_PER_FILE = 50  # claims in one 835 file
MAX_ENTRIES = 100  # entries in one FHIR transaction
MAX_ATTEMPTS = 1000  # tries for a name, birth date and member id nobody has yet

PAID = "paid"
STAFF_ONLY = "staff_only"
NOTES_DO_NOT_SUPPORT = "notes_do_not_support"
# kind -> the adjustment reason code of its denial (None: not denied)
KIND_CODES = {
    "step_therapy": "50",
    "no_prior_authorization": "197",
    "dose_over_limit": "198",
    "not_on_formulary": "50",
    "diagnosis_not_covered": "50",
    NOTES_DO_NOT_SUPPORT: "50",
    STAFF_ONLY: None,  # one of STAFF_CODES
    PAID: None,
}
KINDS = tuple(KIND_CODES)
STAFF_CODES = ("16", "18", "22", "29", "31", "109")
# Twenty claims: what a clinic's remittance holds, more paid than denied.
PATTERN = (
    (PAID,) * 6
    + (STAFF_ONLY,) * 3
    + ("step_therapy", "no_prior_authorization", "dose_over_limit", "not_on_formulary") * 2
    + ("diagnosis_not_covered",)
    + (NOTES_DO_NOT_SUPPORT,) * 2
)
# Some letters are missing, some patients are twins or not in the records, some letters have no
# deadline; of every ten claims of the agent's route one of each, the rest as they should be.
NO_LETTER = "no_letter"
TWINS = "twin_patients"
NOT_IN_RECORDS = "patient_not_in_records"
NO_DEADLINE = "no_deadline"
CYCLE = (NO_LETTER, TWINS, NOT_IN_RECORDS, NO_DEADLINE) + ("",) * 6

NO_DEADLINE_MESSAGE = "You may appeal within 180 days of the date of this letter."


class Refused(Exception):
    """The target cannot be written, or the size is not allowed. Safe to show."""


@dataclass
class Person:
    given: str
    family: str
    birth: date
    member_id: str
    patient_id: str

    @property
    def plain(self) -> str:
        return f"{self.given} {self.family}"


@dataclass
class Claim:
    number: int  # 1-based position
    kind: str
    variant: str
    person: Person
    twin: Person | None
    plan: str
    clinic: str
    drug: str
    condition: str
    tried: list[str]
    charge_cents: int
    paid_cents: int
    code: str | None
    letter_day: date
    visits: list[date] = field(default_factory=list)

    @property
    def payer_claim(self) -> str:
        return f"PCN-{self.number:06d}"

    @property
    def clinic_claim(self) -> str:
        return f"CLN-{self.number:06d}"

    @property
    def agent(self) -> bool:
        return self.code in ("50", "197", "198")


# --- the claims ------------------------------------------------------------


def _kinds(rng: random.Random, count: int) -> list[str]:
    pool = [PATTERN[i % len(PATTERN)] for i in range(count)]
    for i in range(min(count, len(KINDS))):
        if count < len(PATTERN):
            pool[i] = KINDS[i]  # a small clinic still shows every kind
    rng.shuffle(pool)
    return pool


def _person(rng: random.Random, used: set, index: int, suffix: str = "") -> Person:
    for _ in range(MAX_ATTEMPTS):
        given = rng.choice(lists.GIVEN_NAMES)
        family = rng.choice(lists.FAMILY_NAMES)
        birth = date(1950, 1, 1) + timedelta(days=rng.randrange(0, 365 * 65))
        member_id = f"INV{rng.randrange(1_000_000, 10_000_000)}"
        if (given, family, birth) not in used and ("id", member_id) not in used:
            used.add((given, family, birth))
            used.add(("id", member_id))
            return Person(given, family, birth, member_id, f"pat-{index:06d}{suffix}")
    raise Refused("The lists are too small for this many different people.")


def make_claims(count: int, seed: int, day: date = BASE_DAY) -> list[Claim]:
    if not isinstance(count, int) or not 1 <= count <= MAX_CLAIMS:
        raise Refused(f"The number of claims must be from 1 to {MAX_CLAIMS}.")
    rng = random.Random(f"invented-clinic-{seed}")
    kinds = _kinds(rng, count)
    offset = rng.randrange(len(CYCLE))
    used: set = set()
    eligible = 0
    claims: list[Claim] = []
    for index, kind in enumerate(kinds, start=1):
        person = _person(rng, used, index)
        charge = rng.randrange(200, 9000) * 100 + rng.choice((0, 50))
        code = KIND_CODES[kind] or (rng.choice(STAFF_CODES) if kind == STAFF_ONLY else None)
        paid = 0 if code else charge * 8 // 10
        agent = code in ("50", "197", "198")
        variant = ""
        if agent and kind != NOTES_DO_NOT_SUPPORT:
            variant = CYCLE[(eligible + offset) % len(CYCLE)]
            eligible += 1
        twin = None
        if variant == TWINS:
            twin = _person(rng, used, index, "b")
            twin = Person(
                person.given, person.family, person.birth, twin.member_id, twin.patient_id
            )
        letter_day = day - timedelta(days=rng.randrange(1, 40))
        visits = sorted({day - timedelta(days=rng.randrange(40, 330)) for _ in range(2)})
        claims.append(
            Claim(
                number=index,
                kind=kind,
                variant=variant,
                person=person,
                twin=twin,
                plan=rng.choice(lists.PLANS),
                clinic=rng.choice(lists.CLINICS),
                drug=rng.choice(lists.DRUGS),
                condition=rng.choice(lists.CONDITIONS),
                tried=rng.sample(lists.TRIED_DRUGS, 2),
                charge_cents=charge,
                paid_cents=paid,
                code=code,
                letter_day=letter_day,
                visits=visits,
            )
        )
    return claims


# --- the 835 files ---------------------------------------------------------


def _amount(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def _long(day: date) -> str:
    return f"{calendar.month_name[day.month]} {day.day}, {day.year}"


def _segments(plan: str, claims: list[Claim], control: int, day: date) -> bytes:
    stamp = day.strftime("%Y%m%d")
    short = day.strftime("%y%m%d")
    total = sum(c.paid_cents for c in claims)
    isa = (
        f"ISA*00*{'':10}*00*{'':10}*ZZ*{'INVENTEDPAYER':15}*ZZ*{'INVENTEDCLINIC':15}"
        f"*{short}*1200*^*00501*{control:09d}*0*P*:"
    )
    body = [
        ["GS", "HP", "INVENTEDPAYER", "INVENTEDCLINIC", stamp, "1200", "1", "X", "005010X221A1"],
        ["ST", "835", "0001"],
        ["BPR", "I", _amount(total), "C", "CHK"] + [""] * 11 + [stamp],
        ["TRN", "1", f"TRACE{control:06d}", "1999999999"],
        ["N1", "PR", plan],
        ["N1", "PE", claims[0].clinic],
    ]
    for c in claims:
        status = "4" if c.code else "1"
        body.append(
            ["CLP", c.clinic_claim, status, _amount(c.charge_cents), _amount(c.paid_cents)]
            + ["", "12", c.payer_claim]
        )
        body.append(
            [
                "NM1",
                "QC",
                "1",
                c.person.family,
                c.person.given,
                "",
                "",
                "",
                "MI",
                c.person.member_id,
            ]
        )
        body.append(["SVC", "HC:X0001", _amount(c.charge_cents), _amount(c.paid_cents), "", "1"])
        if c.code:
            body.append(["CAS", "CO", c.code, _amount(c.charge_cents)])
        else:
            body.append(["CAS", "CO", "45", _amount(c.charge_cents - c.paid_cents)])
    body.append(["SE", str(len(body)), "0001"])  # ST to SE counted; `body` also holds the GS
    body.append(["GE", "1", "1"])
    body.append(["IEA", "1", f"{control:09d}"])
    if len(isa) != 105:
        raise AssertionError("the ISA segment is not 106 characters long")
    lines = [isa + "~"] + ["*".join(s) + "~" for s in body]
    return ("\n".join(lines) + "\n").encode()


def era_files(claims: list[Claim], day: date) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for plan in lists.PLANS:
        mine = [c for c in claims if c.plan == plan]
        for start in range(0, len(mine), CLAIMS_PER_FILE):
            control = len(files) + 1
            chunk = mine[start : start + CLAIMS_PER_FILE]
            files[f"835/era-{control:05d}.835"] = _segments(plan, chunk, control, day)
    return files


# --- the letters -----------------------------------------------------------


def _reason(c: Claim) -> str:
    return {
        "step_therapy": f"{c.drug} is not covered unless two preferred drugs were tried first.",
        "no_prior_authorization": f"{c.drug} needs a prior authorization and none was on file.",
        "dose_over_limit": f"The dose of {c.drug} is over the plan's limit of 30 units a month.",
        "not_on_formulary": f"{c.drug} is not on the plan's formulary.",
        "diagnosis_not_covered": f"{c.drug} is not covered for {c.condition}.",
        NOTES_DO_NOT_SUPPORT: f"The notes sent do not support that {c.drug} is needed.",
    }[c.kind]


def letter_text(c: Claim) -> str:
    lines = [
        f"{lists.MARKER}: this letter is made up and describes no real person.",
        c.plan,
        f"Date of this letter: {_long(c.letter_day)}",
        f"Member: {c.person.plain}",
    ]
    if c.variant != TWINS:  # a letter that names no member id cannot tell twins apart
        lines.append(f"Member ID: {c.person.member_id}")
    lines += [
        f"Birth date: {_long(c.person.birth)}",
        f"Claim number: {c.payer_claim}",
        "",
        f"We denied {c.drug}. {_reason(c)} You owe {_money(c.charge_cents)}.",
    ]
    if c.variant != NO_DEADLINE:
        lines.append(NO_DEADLINE_MESSAGE)
    return "\n".join(lines) + "\n"


def has_letter(c: Claim) -> bool:
    return c.agent and c.variant != NO_LETTER


def letter_files(claims: list[Claim]) -> dict[str, bytes]:
    return {
        f"letters/letter-{c.payer_claim}.txt": letter_text(c).encode()
        for c in claims
        if has_letter(c)
    }


# --- the patient records ---------------------------------------------------


def _note(c: Claim, person: Person, visit: date, position: int) -> str:
    a, b = c.tried
    body = {
        "step_therapy": [
            f"{a} was tried for 12 weeks without relief.",
            f"{b} was tried for 8 weeks and stopped for side effects. {c.drug} is now needed.",
        ],
        "no_prior_authorization": [
            f"{a} was tried for 12 weeks without relief.",
            f"A prior authorization for {c.drug} was requested on {visit.isoformat()}.",
        ],
        "dose_over_limit": [
            f"{a} was tried for 12 weeks without relief.",
            f"The dose of {c.drug} was raised because the lower dose gave no relief.",
        ],
        "not_on_formulary": [
            f"{a} was tried for 12 weeks without relief.",
            f"{b} was tried for 8 weeks without relief. {c.drug} is the one that works.",
        ],
        "diagnosis_not_covered": [
            f"{a} was tried for 12 weeks without relief.",
            f"{c.condition} was confirmed by a test on {visit.isoformat()}. {c.drug} treats it.",
        ],
    }.get(c.kind, ["Routine visit. Nothing new to report. No drug was tried."] * 2)
    if person is not c.person:  # the twin's record is a thin one
        body = ["Routine visit. Nothing new to report. No drug was tried."] * 2
    return (
        "\n".join(
            [
                f"{lists.MARKER}: this note is made up and describes no real person.",
                f"Clinic: {c.clinic}",
                f"Visit date: {visit.isoformat()}",
                f"Patient: {person.plain}",
                f"Condition: {c.condition}",
                body[position],
            ]
        )
        + "\n"
    )


def _entry(resource: dict) -> dict:
    url = f"{resource['resourceType']}/{resource['id']}"
    return {"resource": resource, "request": {"method": "PUT", "url": url}}


def _record(c: Claim, person: Person, visits: list[date]) -> list[dict]:
    pid = person.patient_id
    subject = {"reference": f"Patient/{pid}"}
    resources: list[dict] = [
        {
            "resourceType": "Patient",
            "id": pid,
            "identifier": [{"system": "urn:invented:member-id", "value": person.member_id}],
            "name": [{"family": person.family, "given": [person.given]}],
            "birthDate": person.birth.isoformat(),
        }
    ]
    for k, visit in enumerate(visits):
        text = _note(c, person, visit, k % 2).encode()
        resources.append(
            {
                "resourceType": "DocumentReference",
                "id": f"doc-{pid[4:]}-{k + 1}",
                "status": "current",
                "category": [
                    {"coding": [{"system": "urn:invented:category", "code": "clinical-note"}]}
                ],
                "subject": subject,
                "date": f"{visit.isoformat()}T09:00:00Z",
                "content": [
                    {
                        "attachment": {
                            "contentType": "text/plain",
                            "data": base64.b64encode(text).decode(),
                        }
                    }
                ],
            }
        )
    resources.append(
        {
            "resourceType": "Condition",
            "id": f"cond-{pid[4:]}",
            "clinicalStatus": {"text": "active"},
            "code": {"text": c.condition},
            "subject": subject,
            "onsetDateTime": visits[0].isoformat(),
        }
    )
    resources.append(
        {
            "resourceType": "MedicationRequest",
            "id": f"med-{pid[4:]}",
            "status": "stopped",
            "intent": "order",
            "medicationCodeableConcept": {"text": c.tried[0]},
            "subject": subject,
            "authoredOn": visits[0].isoformat(),
            "dosageInstruction": [{"text": "One a day, invented"}],
        }
    )
    return [_entry(r) for r in resources]


def bundle_files(claims: list[Claim]) -> dict[str, bytes]:
    """Transactions of whole patients, each of at most MAX_ENTRIES entries."""
    groups: list[list[dict]] = []
    for c in claims:
        if c.variant == NOT_IN_RECORDS:
            continue
        groups.append(_record(c, c.person, c.visits))
        if c.twin is not None:
            groups.append(_record(c, c.twin, c.visits[:1]))
    bundles: list[list[dict]] = [[]]
    for group in groups:
        if bundles[-1] and len(bundles[-1]) + len(group) > MAX_ENTRIES:
            bundles.append([])
        bundles[-1].extend(group)
    files = {}
    for n, entries in enumerate(bundles, start=1):
        if not entries:
            continue
        whole = {"resourceType": "Bundle", "type": "transaction", "entry": entries}
        files[f"fhir/bundle-{n:05d}.json"] = (
            json.dumps(whole, indent=1, sort_keys=True) + "\n"
        ).encode()
    return files


# --- the whole folder ------------------------------------------------------


def kinds_csv(claims: list[Claim]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["claim_number", "kind", "route", "variant"])
    for c in claims:
        route = "agent" if c.agent else ("staff" if c.code else "none")
        writer.writerow([c.payer_claim, c.kind, route, c.variant])
    return out.getvalue().encode()


def make_files(count: int, seed: int, day: date = BASE_DAY) -> dict[str, bytes]:
    claims = make_claims(count, seed, day)
    files = {"kinds.csv": kinds_csv(claims)}
    files.update(era_files(claims, day))
    files.update(letter_files(claims))
    files.update(bundle_files(claims))
    return files


def write_clinic(out: Path, count: int, seed: int, day: date = BASE_DAY) -> int:
    """Write the folder; the number of files. Refuses a folder that exists and is not empty."""
    out = Path(out)
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise Refused("The output must be a folder.")
    if out.is_dir() and any(out.iterdir()):
        raise Refused("The output folder is not empty. Choose a new folder.")
    files = make_files(count, seed, day)  # a refused size ends here, before any write
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=f".{out.name}.partial-", dir=out.parent))
    try:
        for name, data in files.items():
            target = temp / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if out.is_dir():
            out.rmdir()
        os.replace(temp, out)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return len(files)
