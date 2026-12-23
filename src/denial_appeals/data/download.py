"""Download the Pharmacy / Medical Necessity IMR determinations as JSONL."""

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

API_URL = "https://data.chhs.ca.gov/api/3/action/datastore_search"
RESOURCE_ID = "3340c5d7-4054-4d03-90e0-5f44290ed095"
FILTERS = {"TreatmentCategory": "Pharmacy", "Type": "Medical Necessity"}
PAGE_SIZE = 5000
MAX_TRIES = 8
RETRY_WAIT = 1.0  # seconds before the second try of a page; each later wait doubles
MAX_WAIT = 16.0  # the longest wait between two tries; 7 waits sum to at most 63 s
MAX_PAGES = 100  # pages one download may read; more is an error, not a longer download
TIMEOUT = 60  # seconds one request may take before it counts as a failed try
DEFAULT_OUT = Path("data/raw/imr.jsonl")
# The portal answers 403 to some automated clients, so the request names a plain client.
HEADERS = {"User-Agent": "denial-appeals-data/0.1", "Accept": "application/json"}


def _wait(attempt: int) -> float:
    """The wait before try number `attempt` (1-based after the first), doubling to MAX_WAIT."""
    return min(RETRY_WAIT * 2 ** (attempt - 1), MAX_WAIT)


def _url(offset: int) -> str:
    query = urllib.parse.urlencode(
        {
            "resource_id": RESOURCE_ID,
            "filters": json.dumps(FILTERS),
            "sort": "_id",
            "limit": PAGE_SIZE,
            "offset": offset,
        }
    )
    return f"{API_URL}?{query}"


def _page(fetch: Callable[[str], bytes], offset: int) -> dict:
    """One page, tried up to MAX_TRIES times in all, RETRY_WAIT apart; raises the last error."""
    last: Exception | None = None
    for attempt in range(MAX_TRIES):
        if attempt:
            time.sleep(_wait(attempt))
        try:
            body = json.loads(fetch(_url(offset)))
            return body["result"]
        except (
            urllib.error.URLError,
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
        ) as exc:
            # HTTPError is a URLError; ValueError and KeyError cover a body cut short,
            # not JSON, or without a result
            last = exc
    raise RuntimeError(f"page at offset {offset} failed {MAX_TRIES} times") from last


def default_fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def download(out: Path, fetch: Callable[[str], bytes]) -> int:
    records: list[dict] = []
    total: int | None = None
    pages = 0
    while total is None or len(records) < total:
        if pages == MAX_PAGES:
            raise RuntimeError(f"more than {MAX_PAGES} pages read, stopped at {len(records)} rows")
        result = _page(fetch, len(records))
        pages += 1
        if total is None:
            total = int(result["total"])
        elif int(result["total"]) != total:
            raise RuntimeError(f"the API's total changed from {total} to {result['total']}")
        rows = result["records"]
        if not rows and len(records) < total:
            raise RuntimeError(f"got {len(records)} rows, the API's total is {total}")
        records.extend(rows)
    if len(records) != total:
        raise RuntimeError(f"got {len(records)} rows, the API's total is {total}")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return len(records)


def main(argv: list[str] | None = None, fetch: Callable[[str], bytes] = default_fetch) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", nargs="?", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        count = download(args.out, fetch)
    except RuntimeError as exc:
        print(f"download failed: {exc}", file=sys.stderr)
        return 1
    print(f"{count} records written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
