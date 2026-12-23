"""Find a patient in a FHIR R4 record system and bring the clinical notes as text.

Only GET is used. The token goes only to the address given, never to another
scheme, host or port, and a redirect is never followed.
"""

import base64
import binascii
import calendar
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser

TIMEOUT_SECONDS = 20
MAX_PAGES = 20
MAX_NAME_READINGS = 4  # ways of splitting a name searched; more and the name is not searched
MAX_NOTES = 10
NOTE_MONTHS = 24
MAX_NOTE_BYTES = 1024 * 1024
MAX_BODY_BYTES = 8 * 1024 * 1024
PLAIN_HOSTS = ("127.0.0.1", "localhost", "ehr")
NOTE_TYPES = ("text/plain", "text/html")

Fetch = Callable[[str, dict[str, str], float], tuple[int, bytes]]


class NoMatch(Exception):
    """No single patient could be told apart; a person must look. Safe to show."""


class EhrFailed(Exception):
    """The record system did not answer well; it can be tried again. Safe to show."""


@dataclass
class Patient:
    id: str
    name: str
    birth_date: date | None


@dataclass
class Documents:
    texts: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)


def check_base_url(url: str) -> str:
    """The address without a final slash, or ValueError (the message never holds the address)."""
    if not isinstance(url, str) or not url.strip() or url != url.strip():
        raise ValueError("The record system address is empty.")
    if any(ord(c) < 32 or c == "\x7f" or c == "\\" for c in url) or "?" in url or "#" in url:
        raise ValueError("The record system address must not have a query or a fragment.")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        raise ValueError("The record system address is not valid.") from None
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise ValueError("The record system address must not have a user or a password.")
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("The record system address must start with https:// and name a host.")
    if parts.scheme == "http" and host not in PLAIN_HOSTS:
        raise ValueError("The record system address must be https.")
    return url.rstrip("/")


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme, 0)
        return parts.scheme, (parts.hostname or "").lower(), port
    except ValueError:
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _urllib_fetch(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, b""


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.casefold().split())


def _words(text: str) -> list[str]:
    return _fold(text.replace("-", " ")).split()


@dataclass(frozen=True)
class _Reading:
    """One way to read a member name: its given words, its last name, and that as written."""

    given: list[str]
    last: list[str]
    written: str
    sure: bool  # a comma says where the last name ends


def _readings(member_name: str) -> list[_Reading]:
    """Every way to read the name, the longest last name first.

    "Ana Maria Lopez Garcia" does not say where the last name starts, so each reading is
    searched and compared whole; "Lopez Garcia, Ana Maria" has one reading.
    """
    name = " ".join((member_name or "").split())
    if "," in name:
        last, _, first = name.partition(",")
        found = [_Reading(_words(first), _words(last), last.strip(), True)]
    else:
        parts = name.split()
        found = [
            _Reading(
                _words(" ".join(parts[:i])), _words(" ".join(parts[i:])), " ".join(parts[i:]), False
            )
            for i in range(1, len(parts))
        ]
    return [f for f in found if f.last]


def _given_agrees(reading: _Reading, given: list[str]) -> bool:
    """The first given word must agree and, with no comma, every other one too.

    A lone initial agrees with a middle name that starts with it, or with none recorded.
    """
    if not given or reading.given[0] != given[0]:
        return False
    if reading.sure:
        return True
    others = given[1:]
    return all(
        word in others or (len(word) == 1 and (not others or any(o[0] == word for o in others)))
        for word in (w.rstrip(".") for w in reading.given[1:])
    )


def _parse_date(value: object) -> date | None:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10]):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _months_back(today: date, months: int) -> date:
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    month += 1
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


class _TextOfHtml(HTMLParser):
    BLOCKS = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _html_to_text(html: str) -> str:
    parser = _TextOfHtml()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _one_line(value: object) -> str:
    return " ".join(str(value or "").split())


def _concept(concept: object) -> str:
    if not isinstance(concept, dict):
        return ""
    if concept.get("text"):
        return _one_line(concept["text"])
    for coding in concept.get("coding") or []:
        if isinstance(coding, dict) and (coding.get("display") or coding.get("code")):
            return _one_line(coding.get("display") or coding.get("code"))
    return ""


def _codes(concept: object) -> list[str]:
    codings = concept.get("coding") if isinstance(concept, dict) else None
    return [str(c.get("code")) for c in codings or [] if isinstance(c, dict) and c.get("code")]


class Ehr:
    def __init__(self, base_url: str, token: str | None, fetch: Fetch | None = None):
        self.base_url = check_base_url(base_url)
        self._origin = _origin(self.base_url)
        self._token = token
        self._fetch = fetch or _urllib_fetch

    # --- requests -------------------------------------------------------

    def _get(self, url: str, accept: str = "application/fhir+json") -> bytes:
        headers = {"Accept": accept}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            status, body = self._fetch(url, headers, TIMEOUT_SECONDS)
        except TimeoutError:
            raise EhrFailed("The record system did not answer in time.") from None
        except Exception:  # noqa: BLE001 - any failure of the transport is "try again"
            raise EhrFailed("The record system could not be reached.") from None
        if not isinstance(status, int) or not 200 <= status < 300:
            raise EhrFailed("The record system answered with an error.")
        if not isinstance(body, bytes) or len(body) > MAX_BODY_BYTES:
            raise EhrFailed("The record system gave an answer that is not usable.")
        return body

    def _json(self, url: str) -> dict:
        try:
            data = json.loads(self._get(url).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise EhrFailed("The record system gave an answer that is not usable.") from None
        if not isinstance(data, dict):
            raise EhrFailed("The record system gave an answer that is not usable.")
        return data

    def _same_origin(self, url: str) -> bool:
        return self._origin is not None and _origin(url) == self._origin

    def _search(self, resource: str, query: dict[str, str], notes: list[str]) -> list[dict]:
        """The resources of one type from a search, following `next` for at most MAX_PAGES."""
        url: str | None = f"{self.base_url}/{resource}?{urllib.parse.urlencode(query)}"
        found: list[dict] = []
        pages = 0
        while url:
            if pages >= MAX_PAGES:
                notes.append(f"{resource}: more than {MAX_PAGES} pages, the rest was not read")
                break
            page = url
            bundle = self._json(page)
            pages += 1
            if bundle.get("resourceType") != "Bundle":
                raise EhrFailed("The record system gave an answer that is not usable.")
            for entry in bundle.get("entry") or []:
                item = entry.get("resource") if isinstance(entry, dict) else None
                if isinstance(item, dict) and item.get("resourceType") == resource:
                    found.append(item)
            url = None
            for link in bundle.get("link") or []:
                if isinstance(link, dict) and link.get("relation") == "next" and link.get("url"):
                    target = urllib.parse.urljoin(page, str(link["url"]))
                    if self._same_origin(target):
                        url = target
                    else:
                        notes.append(f"{resource}: a next page at another address was not followed")
                    break
        return found

    # --- the patient ----------------------------------------------------

    @staticmethod
    def _patient_of(resource: dict) -> Patient | None:
        pid = resource.get("id")
        if not isinstance(pid, str) or not pid:
            return None
        names = [n for n in resource.get("name") or [] if isinstance(n, dict)]
        name = names[0] if names else {}
        given = [str(g) for g in name.get("given") or []]
        full = " ".join(given + ([str(name["family"])] if name.get("family") else []))
        return Patient(pid, full, _parse_date(resource.get("birthDate")))

    @staticmethod
    def _disagreement(
        resource: dict, patient: Patient | None, readings: list[_Reading], birth: date | None
    ) -> str | None:
        """Which of "last name", "birth date" or "first name" disagrees, or None."""
        names = [n for n in resource.get("name") or [] if isinstance(n, dict)]
        same = [
            (reading, _words(" ".join(g for g in n.get("given") or [] if isinstance(g, str))))
            for n in names
            for reading in readings
            if reading.last == _words(str(n.get("family") or ""))
        ]
        if patient is None or not same:
            return "last name"
        if birth is not None and patient.birth_date is not None and patient.birth_date != birth:
            return "birth date"
        # A family often shares one member id, so the last name alone does not tell who it is:
        # with no first name in the letter, only a birth date known on both sides does.
        dated = birth is not None and patient.birth_date == birth
        for reading, given in same:
            if _given_agrees(reading, given) if reading.given else dated:
                return None
        return "first name"

    def _patients(self, query: dict[str, str]) -> list[dict]:
        """Every patient of a search; when some could not be read, one match is not certain."""
        unread: list[str] = []
        found = self._search("Patient", query, unread)
        if unread:
            raise NoMatch("The record system has more patients to compare than could be read.")
        return found

    def find(self, member_name: str, member_id: str | None, birth_date: date | None) -> Patient:
        readings = _readings(member_name)
        if not readings:
            raise NoMatch("The member name has no last name, so no patient can be matched.")
        member_id = (member_id or "").strip()
        if not member_id and birth_date is None:
            raise NoMatch("There is no member id and no birth date to find the patient by.")
        if member_id:
            found = self._patients({"identifier": member_id})
            if len(found) > 1:
                raise NoMatch("The member id matches more than one patient.")
            if found:
                patient = self._patient_of(found[0])
                why = self._disagreement(found[0], patient, readings, birth_date)
                if why or patient is None:
                    raise NoMatch(f"The patient found by member id has another {why}.")
                return patient
        if birth_date is None:
            raise NoMatch("No patient has this member id, and there is no birth date to search by.")
        if len(readings) > MAX_NAME_READINGS:
            raise NoMatch("The member name is too long to match by name and birth date.")
        agreeing: dict[str, Patient] = {}
        why = ""
        for reading in readings:
            query = {"family": reading.written, "birthdate": birth_date.isoformat()}
            for resource in self._patients(query):
                patient = self._patient_of(resource)
                reason = self._disagreement(resource, patient, readings, birth_date)
                if reason is None and patient is not None:
                    agreeing[patient.id] = patient
                else:
                    why = why or str(reason)
        if len(agreeing) > 1:
            raise NoMatch("More than one patient has this name and birth date.")
        if agreeing:
            return next(iter(agreeing.values()))
        if why:
            raise NoMatch(f"The patient found has another {why}.")
        raise NoMatch("No patient has this name and birth date.")

    # --- the documents --------------------------------------------------

    @staticmethod
    def _is_other_patient(resource: dict, patient: Patient) -> bool:
        subject = resource.get("subject") or resource.get("patient")
        if not isinstance(subject, dict) or not subject.get("reference"):
            return False
        reference = str(subject["reference"]).rstrip("/")
        return reference.rsplit("/", 2)[-2:] != ["Patient", patient.id]

    def documents(self, patient: Patient, today: date) -> Documents:
        out = Documents()
        pid = patient.id
        refs = self._search(
            "DocumentReference", {"patient": pid, "category": "clinical-note"}, out.skipped
        )
        conditions = self._search("Condition", {"patient": pid}, out.skipped)
        medications = self._search("MedicationRequest", {"patient": pid}, out.skipped)

        cutoff = _months_back(today, NOTE_MONTHS)
        dated: list[tuple[date, dict]] = []
        for ref in refs:
            label = f"DocumentReference/{_one_line(ref.get('id'))}"
            if self._is_other_patient(ref, patient):
                out.skipped.append(f"{label}: belongs to another patient")
                continue
            context = ref.get("context") if isinstance(ref.get("context"), dict) else {}
            period = context.get("period") if isinstance(context.get("period"), dict) else {}
            when = _parse_date(ref.get("date")) or _parse_date(period.get("start"))
            if when is None:
                out.skipped.append(f"{label}: has no date")
                continue
            if when < cutoff:
                continue
            dated.append((when, ref))
        dated.sort(key=lambda pair: pair[0], reverse=True)

        counts: dict[date, int] = {}
        kept = 0
        for when, ref in dated:
            if kept >= MAX_NOTES:
                break
            label = f"DocumentReference/{_one_line(ref.get('id'))}"
            if (
                ref.get("status") == "entered-in-error"
                or ref.get("docStatus") == "entered-in-error"
            ):
                out.skipped.append(f"{label}: entered in error")
                continue
            text = self._note_text(ref, label, out.skipped)
            if text is None:
                continue
            counts[when] = counts.get(when, 0) + 1
            out.texts[f"ehr_note_{when.isoformat()}_{counts[when]}.txt"] = text
            kept += 1

        self._list_file(
            out, "ehr_conditions.txt", conditions, patient, self._condition_line, "Condition"
        )
        self._list_file(
            out,
            "ehr_medications.txt",
            medications,
            patient,
            self._medication_line,
            "MedicationRequest",
        )
        return out

    def _note_text(self, ref: dict, label: str, skipped: list[str]) -> str | None:
        contents = [c for c in ref.get("content") or [] if isinstance(c, dict)]
        attachment = next(
            (c["attachment"] for c in contents if isinstance(c.get("attachment"), dict)), None
        )
        if attachment is None:
            skipped.append(f"{label}: has no content")
            return None
        ctype = str(attachment.get("contentType") or "")
        raw: bytes | None = None
        if attachment.get("data"):
            data = str(attachment["data"])
            if len(data) > MAX_NOTE_BYTES * 4 // 3 + 8:
                skipped.append(f"{label}: over 1 MB")
                return None
            raw = self._decode(data)
        elif attachment.get("url"):
            url = urllib.parse.urljoin(f"{self.base_url}/", str(attachment["url"]))
            if not self._same_origin(url):
                skipped.append(f"{label}: its address is at another host, not followed")
                return None
            binary = self._json(url)
            if binary.get("contentType"):
                ctype = str(binary["contentType"])
            raw = self._decode(str(binary.get("data") or ""))
        if raw is None:
            skipped.append(f"{label}: its content could not be decoded")
            return None
        if len(raw) > MAX_NOTE_BYTES:
            skipped.append(f"{label}: over 1 MB")
            return None
        base = ctype.split(";")[0].strip().lower()
        if base not in NOTE_TYPES:
            skipped.append(f"{label}: type {_one_line(base) or 'unknown'} is not read")
            return None
        text = raw.decode("utf-8", errors="replace")
        return _html_to_text(text) if base == "text/html" else text

    @staticmethod
    def _decode(data: str) -> bytes | None:
        try:
            return base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return None

    @staticmethod
    def _condition_line(item: dict) -> tuple[str, str]:
        when = _one_line(item.get("onsetDateTime") or item.get("recordedDate"))[:10]
        status = _concept(item.get("clinicalStatus"))
        verification = " ".join(_codes(item.get("verificationStatus")))
        what = _concept(item.get("code")) or "unnamed condition"
        return verification, f"{when or 'no date'} | {status or 'no status'} | {what}"

    @staticmethod
    def _medication_line(item: dict) -> tuple[str, str]:
        when = _one_line(item.get("authoredOn"))[:10]
        what = _concept(item.get("medicationCodeableConcept"))
        if not what and isinstance(item.get("medicationReference"), dict):
            what = _one_line(item["medicationReference"].get("display"))
        doses = [d for d in item.get("dosageInstruction") or [] if isinstance(d, dict)]
        dose = _one_line(doses[0].get("text")) if doses else ""
        line = f"{when or 'no date'} | {_one_line(item.get('status')) or 'no status'} | " + (
            what or "unnamed medication"
        )
        return "", line + (f" | {dose}" if dose else "")

    def _list_file(
        self, out: Documents, name: str, items: list[dict], patient: Patient, line_of, kind: str
    ) -> None:
        lines: list[str] = []
        for item in items:
            label = f"{kind}/{_one_line(item.get('id'))}"
            if self._is_other_patient(item, patient):
                out.skipped.append(f"{label}: belongs to another patient")
                continue
            if item.get("status") == "entered-in-error":
                out.skipped.append(f"{label}: entered in error")
                continue
            verification, line = line_of(item)
            if "entered-in-error" in verification:
                out.skipped.append(f"{label}: entered in error")
                continue
            lines.append(line)
        if lines:
            out.texts[name] = "\n".join(lines) + "\n"
