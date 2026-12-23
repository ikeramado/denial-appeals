"""Cases kept as files under the home: nothing is held in memory."""

import json
import os
import re
import secrets
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

HOME_ENV = "DENIAL_APPEALS_HOME"
DEFAULT_HOME = Path("data/app")
CASE_ID = re.compile(r"^case-[0-9]{8}-[0-9]{6}-[a-z0-9]{4}$")
FIELDS = ("member_name", "plan_name", "claim_number", "service", "age_range")
AGE_RANGES = ("0 to 10", "11 to 20", "21 to 30", "31 to 40", "41 to 50", "51 to 64", "65+")
MAX_FIELD_CHARS = 500
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
ID_ATTEMPTS = 10
ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


class Refused(ValueError):
    """An input the store refuses; the message is safe to show."""


def default_home() -> Path:
    value = os.environ.get(HOME_ENV)
    return Path(value) if value else DEFAULT_HOME


def valid_id(case_id: object) -> bool:
    return isinstance(case_id, str) and CASE_ID.fullmatch(case_id) is not None


def write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write a temporary file next to path, then rename it over path."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _newest_key(case: dict) -> tuple:
    created = case.get("created")
    return (case["id"][:20], created if isinstance(created, str) else "", case["id"])


class Store:
    def __init__(self, home: Path):
        self.home = Path(home)

    @property
    def cases_dir(self) -> Path:
        return self.home / "cases"

    def _dir(self, case_id: str) -> Path:
        if not valid_id(case_id):
            raise Refused("Unknown case.")
        return self.cases_dir / case_id

    @staticmethod
    def _clean_fields(fields: dict, required: bool, only_given: bool = False) -> dict:
        clean = {}
        for key in FIELDS:
            if only_given and key not in fields:
                continue
            value = fields.get(key)
            if value is None and not required:
                value = ""
            if not isinstance(value, str) or (required and not value.strip()):
                raise Refused(f"The field {key} is required.")
            if "\n" in value or "\r" in value or "\x00" in value:
                raise Refused(f"The field {key} must be on one line.")
            value = value.strip()
            if len(value) > MAX_FIELD_CHARS:
                raise Refused(f"The field {key} is too long.")
            clean[key] = value
        if clean.get("age_range", "") not in AGE_RANGES and (required or clean.get("age_range")):
            raise Refused("The age range is not one of the listed values.")
        return clean

    def open_case(self, fields: dict) -> str:
        """A case whose fields may be missing yet (kept as "")."""
        return self._create(self._clean_fields(fields, required=False))

    def set_fields(self, case_id: str, fields: dict) -> None:
        """Change only the fields given; the others stay as they were."""
        clean = self._clean_fields(fields, required=False, only_given=True)
        data = self.case(case_id)
        if data is None:
            raise Refused("Unknown case.")
        data.pop("id", None)
        data.update(clean)
        write_atomic(self._dir(case_id) / "case.json", json.dumps(data, indent=2).encode())

    def new_case(self, fields: dict) -> str:
        return self._create(self._clean_fields(fields, required=True))

    def _create(self, clean: dict) -> str:
        now = datetime.now(UTC)
        clean["created"] = now.isoformat(timespec="microseconds")
        self.cases_dir.mkdir(parents=True, exist_ok=True)
        for _ in range(ID_ATTEMPTS):
            suffix = "".join(secrets.choice(ID_ALPHABET) for _ in range(4))
            case_id = f"case-{now:%Y%m%d-%H%M%S}-{suffix}"
            path = self.cases_dir / case_id
            try:
                path.mkdir()
            except FileExistsError:
                continue
            try:
                (path / "documents").mkdir()
                write_atomic(path / "case.json", json.dumps(clean, indent=2).encode())
            except BaseException:
                shutil.rmtree(path, ignore_errors=True)
                raise
            return case_id
        raise Refused("Could not create a case id; try again.")

    def case(self, case_id: str) -> dict | None:
        path = self._dir(case_id) / "case.json"
        try:
            if path.is_symlink():
                return None
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        data["id"] = case_id
        return data

    def cases(self) -> list[dict]:
        try:
            names = [p.name for p in self.cases_dir.iterdir()]
        except OSError:
            return []
        found = [c for n in names if valid_id(n) and (c := self.case(n))]
        # The id starts with its second; within one second the microsecond in `created` breaks
        # the tie, and the id's own suffix settles a tie of both.
        return sorted(found, key=_newest_key, reverse=True)

    @staticmethod
    def clean_name(name: object) -> str:
        """The file name a document is kept under, or Refused."""
        if not isinstance(name, str):
            raise Refused("The file needs a name.")
        name = re.split(r"[/\\]", name)[-1]
        if not name or name.startswith(".") or "\x00" in name or "\n" in name or "\r" in name:
            raise Refused("The file name is not allowed.")
        if len(name.encode()) > 200:
            raise Refused("The file name is too long.")
        return name

    def add_read_document(self, case_id: str, name: str, data: bytes, text: str) -> str:
        """Keep a document and its text as `text/<name>.txt`; neither stays if one fails."""
        name = self.add_document(case_id, name, data)
        try:
            self.write_file(case_id, f"text/{name}.txt", text.encode("utf-8"))
        except BaseException:
            try:
                os.unlink(self._dir(case_id) / "documents" / name)
            except OSError:
                pass
            raise
        return name

    def write_file(self, case_id: str, relative: str, data: bytes) -> None:
        """Write one file of the case atomically; a folder in `relative` is made."""
        path = self._dir(case_id) / relative
        folder = path.parent
        if folder.is_symlink() or path.is_symlink():
            raise Refused("The case folder is not usable.")
        folder.mkdir(parents=True, exist_ok=True)
        write_atomic(path, data)

    def create_file(self, case_id: str, relative: str, data: bytes) -> bool:
        """Write one file of the case only when there is none; False when one is there.

        The file appears whole or not at all: it is written aside and linked into place, and a
        link is refused while the name is taken, so two writers never replace each other.
        """
        path = self._dir(case_id) / relative
        folder = path.parent
        if folder.is_symlink() or path.is_symlink():
            raise Refused("The case folder is not usable.")
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.chmod(tmp, 0o600)
            try:
                os.link(tmp, path)
            except FileExistsError:
                return False
            return True
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def read_file(self, case_id: str, relative: str) -> bytes | None:
        path = self._dir(case_id) / relative
        try:
            if path.is_symlink() or path.parent.is_symlink():
                return None
            return path.read_bytes()
        except OSError:
            return None

    def path(self, case_id: str, relative: str) -> Path:
        return self._dir(case_id) / relative

    def texts(self, case_id: str) -> dict[str, str]:
        """The text of each document that has one, by document name."""
        found = {}
        for name in self.documents(case_id):
            data = self.read_file(case_id, f"text/{name}.txt")
            if data is None:
                continue
            try:
                found[name] = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
        return found

    def add_document(self, case_id: str, name: str, data: bytes) -> str:
        base = self._dir(case_id)
        name = self.clean_name(name)
        if len(data) > MAX_DOCUMENT_BYTES:
            raise Refused("The file is too large.")
        if not (base / "case.json").is_file():
            raise Refused("Unknown case.")
        docs = base / "documents"
        if docs.is_symlink():
            raise Refused("The documents folder is not usable.")
        docs.mkdir(exist_ok=True)
        target = docs / name
        if target.is_symlink() or target.exists():
            raise Refused("A document with this name is already there.")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags, 0o600)
        except FileExistsError:
            raise Refused("A document with this name is already there.") from None
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except BaseException:
            try:
                os.unlink(target)
            except OSError:
                pass
            raise
        return name

    def documents(self, case_id: str) -> list[str]:
        docs = self._dir(case_id) / "documents"
        try:
            if docs.is_symlink():
                return []
            return sorted(p.name for p in docs.iterdir() if p.is_file() and not p.is_symlink())
        except OSError:
            return []
