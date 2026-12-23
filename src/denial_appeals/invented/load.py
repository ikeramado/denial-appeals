"""Send the invented patient records to a test record system, and to no other.

Only `127.0.0.1`, `localhost` and the host `ehr` of the compose file are accepted, so invented
patients cannot reach a real record system. Every bundle is read and checked before any is sent.
A test record system just started takes a while to answer, so the run first waits for it, at
most READY_WAIT_SECONDS, and ends with nothing sent when it never answers. No bundle is retried:
the first answer that is not a success ends the run.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from denial_appeals.ehr.fhir import check_base_url

ALLOWED_HOSTS = ("127.0.0.1", "localhost", "ehr")
MAX_ENTRIES = 100
MAX_BUNDLES = 10_000
MAX_BUNDLE_BYTES = 8 * 1024 * 1024
TIMEOUT_SECONDS = 60
READY_WAIT_SECONDS = 300  # the most the run waits for the record system to answer at all
READY_POLL_SECONDS = 3  # between two looks while it waits
READY_TIMEOUT_SECONDS = 10  # one look


class LoadRefused(Exception):
    """Nothing was sent, or the run ended early. Safe to show."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_target(url: str) -> str:
    """The address without a final slash, or LoadRefused unless the host is a test one."""
    try:
        base = check_base_url(url)
        host = urllib.parse.urlsplit(base).hostname
    except ValueError as error:
        raise LoadRefused(str(error)) from None
    if host not in ALLOWED_HOSTS:
        raise LoadRefused(
            "Invented patients are sent only to 127.0.0.1, localhost or the host ehr. "
            "Nothing was sent."
        )
    return base


def _post(url: str, body: bytes) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"},
    )
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def _ready(base: str) -> bool:
    """Whether the record system answers its capability statement with a success."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(
        base + "/metadata", method="GET", headers={"Accept": "application/fhir+json"}
    )
    try:
        with opener.open(request, timeout=READY_TIMEOUT_SECONDS) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError):  # HTTPError is an OSError: a 503 while it starts
        return False


def wait_ready(base: str, say=lambda text: None, sleep=None, clock=None) -> None:
    """Returns once the record system answers; LoadRefused after READY_WAIT_SECONDS."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    end = clock() + READY_WAIT_SECONDS
    told = False
    while not _ready(base):
        if clock() >= end:
            raise LoadRefused(
                f"The record system did not answer at {base} in {READY_WAIT_SECONDS} seconds. "
                "Nothing was sent. Check that it runs, then run the command again."
            )
        if not told:
            say(
                f"Waiting for the record system at {base} to start "
                f"(at most {READY_WAIT_SECONDS} seconds)..."
            )
            told = True
        sleep(READY_POLL_SECONDS)


def _check_bundle(name: str, data: bytes) -> int:
    """The number of entries; LoadRefused unless the file is a transaction of PUTs."""
    try:
        bundle = json.loads(data)
    except ValueError:
        raise LoadRefused(f"{name} is not JSON. Nothing was sent.") from None
    entries = bundle.get("entry") if isinstance(bundle, dict) else None
    if (
        not isinstance(bundle, dict)
        or bundle.get("resourceType") != "Bundle"
        or bundle.get("type") != "transaction"
        or not isinstance(entries, list)
        or not 1 <= len(entries) <= MAX_ENTRIES
    ):
        raise LoadRefused(f"{name} is not a transaction of 1 to {MAX_ENTRIES} entries.")
    for entry in entries:
        request = entry.get("request") if isinstance(entry, dict) else None
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if not (isinstance(request, dict) and isinstance(resource, dict)):
            raise LoadRefused(f"{name} has an entry with no request or no resource.")
        want = f"{resource.get('resourceType')}/{resource.get('id')}"
        if request.get("method") != "PUT" or request.get("url") != want:
            raise LoadRefused(f"{name} has an entry that is not `PUT {want}`.")
    return len(entries)


def load(folder: Path, url: str, say=lambda text: None, sleep=None, clock=None) -> tuple[int, int]:
    """Send each bundle of the folder once the record system answers; (bundles, entries) sent."""
    base = check_target(url)
    folder = Path(folder)
    names = sorted(p for p in folder.glob("bundle-*.json") if p.is_file() and not p.is_symlink())
    if not names:
        raise LoadRefused("The folder has no bundle-*.json file. Nothing was sent.")
    if len(names) > MAX_BUNDLES:
        raise LoadRefused(f"The folder has more than {MAX_BUNDLES} bundles. Nothing was sent.")
    bundles = []
    for path in names:
        if path.stat().st_size > MAX_BUNDLE_BYTES:
            raise LoadRefused(f"{path.name} is over 8 MB. Nothing was sent.")
        data = path.read_bytes()
        bundles.append((path.name, data, _check_bundle(path.name, data)))
    wait_ready(base, say, sleep, clock)
    sent = entries = 0
    for name, data, count in bundles:
        try:
            status = _post(base, data)
        except OSError:
            raise LoadRefused(
                f"The record system could not be reached at {base}. {sent} of {len(bundles)} "
                "bundles were loaded; run the command again to load them all."
            ) from None
        if not 200 <= status < 300:
            raise LoadRefused(
                f"The record system refused {name} with status {status}. {sent} of "
                f"{len(bundles)} bundles were loaded."
            )
        sent += 1
        entries += count
    return sent, entries
