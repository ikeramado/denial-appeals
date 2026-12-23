"""`python -m denial_appeals.work`: take the files that arrive and prepare each denial.

It runs until it is stopped; `--once` makes one pass and ends. What it prints is counts and case
ids only: never a name, a claim number, a letter's text, the key or the token.
"""

import argparse
import os
import signal
import sys
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta

from denial_appeals.ehr.fhir import Ehr
from denial_appeals.llm.account import CREDIT, KEY
from denial_appeals.llm.meter import NoPrice, NoUsage
from denial_appeals.queue.db import Queue
from denial_appeals.web import settings
from denial_appeals.web.store import Store, default_home
from denial_appeals.work.arrive import FILE_ERRORS, Arrivals
from denial_appeals.work.prepare import Prepare

LEASE_SECONDS = 60
LEASE_RENEW_SECONDS = 15  # while a pass runs, so a long pass keeps the lease
PASS_SECONDS = 2  # between two passes
SETTLE_SECONDS = 1  # between the two looks of a `--once` pass
NO_KEY = (
    "No API key is set: files are taken, but nothing is prepared until a key is saved in Settings."
)
REFUSED = {
    KEY: "The Claude API refused the API key: nothing is prepared until the key works. "
    "Save a new one in Settings.",
    CREDIT: "The Anthropic account has no credit left: nothing is prepared until it has some.",
}
RETRY_SECONDS = 300  # between two tries of a key that was refused
BUSY = "Another program is already working on this home. This one ends."
LOST = "The lease was taken by another program. This one ends."
STOPPED = "A model call of unknown cost was refused: this is a fault of the code. Stopped."


def _utc() -> datetime:
    return datetime.now(UTC)


class _Lease:
    """The home's one lease: taken at the start, renewed while the program works."""

    def __init__(self, queue: Queue, now):
        self.queue = queue
        self.now = now
        self.holder = f"{os.getpid()}-{uuid.uuid4().hex}"
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._beat, daemon=True)

    def take(self) -> bool:
        return self.queue.lease(self.holder, self.now(), LEASE_SECONDS)

    def renew(self) -> bool:
        if not self.take():
            self.lost.set()
        return not self.lost.is_set()

    def _beat(self) -> None:
        while not self._stop.wait(LEASE_RENEW_SECONDS):
            self.renew()

    def start(self) -> None:
        self._thread.start()

    def release(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()
        if not self.lost.is_set():
            self.queue.lease(self.holder, self.now(), 0)  # it ends now, not in 60 seconds


def _ehr(home, make=Ehr):
    values = settings.queue_settings(home)
    if not values["ehr_url"]:
        return None
    try:
        return make(values["ehr_url"], values["ehr_token"] or None)
    except ValueError:
        return None  # an address that is no longer allowed: the items say there is no record system


def main(
    argv=None,
    *,
    client=None,
    now=_utc,
    sleep=time.sleep,
    today=date.today,
    out=None,
    stop: threading.Event | None = None,
) -> int:
    """The exit code: 0 after a stop or `--once`, 1 when it cannot work, 2 on a fault of the code."""
    parser = argparse.ArgumentParser(prog="python -m denial_appeals.work")
    parser.add_argument("--once", action="store_true", help="make one pass and end")
    args = parser.parse_args(argv)
    out = out or sys.stdout
    stop = stop or threading.Event()

    def say(text: str) -> None:
        print(text, file=out, flush=True)

    home = default_home()
    queue = Queue(home)
    lease = _Lease(queue, now)
    if not lease.take():
        say(BUSY)
        return 1
    lease.start()
    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())  # ends after this pass
    arrivals = Arrivals(home, queue, Store(home))
    told_no_key = False
    refused_key, retry_at = None, None  # the key the API refused, and when to try it again
    code = 0
    try:
        while True:
            if not lease.renew():
                say(LOST)
                code = 1
                break
            counts = arrivals.run_pass()
            if args.once:  # one pass needs two looks: a file is taken when both looks agree
                sleep(SETTLE_SECONDS)
                counts = arrivals.run_pass()
            line = (
                f"arrivals: taken {counts.taken}, refused {counts.refused}, "
                f"items {counts.items}, errors {counts.errors}"
            )
            if counts.case_ids:
                line += ", new " + " ".join(counts.case_ids)
            say(line)
            key = settings.api_key(home)
            if key is None:
                if not told_no_key:
                    say(NO_KEY)
                    told_no_key = True
            elif key != refused_key or now() >= retry_at:
                told_no_key = False
                try:
                    moved, problem = _prepare(home, queue, client, key, today)
                except (NoPrice, NoUsage):
                    say(STOPPED)
                    code = 2
                    break
                except FILE_ERRORS as error:  # one pass's fault ends no later pass
                    say(f"prepare: stopped by an error ({type(error).__name__})")
                else:
                    say(f"prepare: moved {moved}")
                    if problem:
                        if key != refused_key:
                            say(REFUSED[problem])
                        refused_key = key
                        retry_at = now() + timedelta(seconds=RETRY_SECONDS)
                    else:
                        refused_key = None
            if args.once or stop.wait(PASS_SECONDS):
                break
    except KeyboardInterrupt:
        pass
    finally:
        lease.release()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    return code


def _prepare(home, queue: Queue, client, key: str, today) -> tuple[int, str | None]:
    """The items that moved, and KEY or CREDIT when the API refused the account."""
    if client is None:
        from denial_appeals.llm import client as llm_client

        client = llm_client.make(key)
    values = settings.queue_settings(home)
    prepare = Prepare(
        Store(home),
        queue,
        client,
        _ehr(home),
        lambda: settings.sender(home),
        float(values["daily_limit_usd"]),
        today,
    )
    moved = prepare.step()
    if settings.api_key(home) == key:  # a key saved during the pass was not tried yet
        if prepare.problem:
            settings.set_key_problem(home, prepare.problem)
        elif prepare.answered:
            settings.set_key_problem(home, None)
    return moved, prepare.problem


if __name__ == "__main__":
    sys.exit(main())
