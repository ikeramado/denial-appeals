import atexit
import json
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile as StarletteUpload
from starlette.requests import ClientDisconnect

from denial_appeals.llm import client as llm_client
from denial_appeals.queue import db as queue_db
from denial_appeals.queue.db import Queue
from denial_appeals.web import approve, margin, queue_view, settings, steps
from denial_appeals.web import demo as demo_mode
from denial_appeals.web.store import (
    AGE_RANGES,
    MAX_DOCUMENT_BYTES,
    Refused,
    Store,
    default_home,
)

HERE = Path(__file__).parent

LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")
TEST_HOST = "testserver"
UPLOAD_PATH = re.compile(r"^/cases/[^/]+/documents$")
MULTIPART_SLACK_BYTES = 1024 * 1024
MAX_FILES_AT_ONCE = 10
UPLOAD_BODY_LIMIT = MAX_DOCUMENT_BYTES * MAX_FILES_AT_ONCE + MULTIPART_SLACK_BYTES
MAX_REASON_CHARS = 1000
QUEUE_ERRORS = (sqlite3.Error, OSError, ValueError)
FORM_BODY_LIMIT = 64 * 1024
SAFE_METHODS = ("GET", "HEAD")


def host_name(host: str) -> str:
    """The host part of a Host header, without the port."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1] if "]" in host else host
    return host.split(":")[0]


class Guard:
    """Refuses a request from another site or host, and a body that is too large.

    The host check stops a page that rebinds its name to this machine from reading the pages.
    A request that changes anything must name this host as its origin (or referrer), so a page
    on another site cannot post a form here. A body is counted while it is received and cut
    off at its limit, before the form parser reads or spools it.
    """

    def __init__(self, app, allowed_hosts=None):
        self.app = app
        # No list given (an app built in a test or by another server): any host is served.
        # `python -m denial_appeals.web` always gives the host it binds.
        self.allowed = (
            None
            if allowed_hosts is None
            else {host_name(h) for h in (*LOCAL_HOSTS, *allowed_hosts)}
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {}
        for key, value in scope["headers"]:
            headers.setdefault(key.decode("latin-1").lower(), value.decode("latin-1"))
        host = headers.get("host", "")
        if self.allowed is not None and host_name(host) not in self.allowed:
            await self._reply(scope, receive, send, 403, "This host is not allowed.")
            return
        if scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        if not self._same_site(headers, host):
            await self._reply(
                scope, receive, send, 403, "This request did not come from this site."
            )
            return
        limit = UPLOAD_BODY_LIMIT if UPLOAD_PATH.match(scope["path"]) else FORM_BODY_LIMIT
        try:
            declared = int(headers.get("content-length", "0"))
        except ValueError:
            await self._reply(scope, receive, send, 400, "The request length is not valid.")
            return
        if declared < 0 or declared > limit:
            await self._reply(scope, receive, send, 413, "The request is too large.")
            return
        state = {"seen": 0, "rejected": False, "started": False}

        async def counted_receive():
            if state["rejected"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > limit:
                    state["rejected"] = True
                    if not state["started"]:
                        await self._reply(scope, receive, send, 413, "The request is too large.")
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if state["rejected"]:
                return
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        await self.app(scope, counted_receive, guarded_send)

    @staticmethod
    def _same_site(headers: dict, host: str) -> bool:
        if headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return False
        source = headers.get("origin") or headers.get("referer")
        if not source:
            # A browser names the origin of every cross-site form post; a request with
            # neither header comes from a client that is not a page on another site.
            return True
        scheme, separator, rest = source.strip().partition("://")
        if not separator or scheme.lower() not in ("http", "https"):
            return False
        netloc = re.split(r"[/?#]", rest, maxsplit=1)[0]
        return netloc.lower() == host.strip().lower()

    @staticmethod
    async def _reply(scope, receive, send, status: int, text: str):
        await PlainTextResponse(text, status_code=status)(scope, receive, send)


EDIT_NOTICE = "Your edits are not checked against the documents."
CHANGED = "Nothing was done: the item changed while you looked at it. Read it again."


def create_app(
    home: Path | None = None,
    allowed_hosts=None,
    model=None,
    demo: bool | None = None,
    today=None,
    now=None,
) -> FastAPI:
    """`model` is the client every model step uses; none means one is built from the API key.

    `today` and `now` are functions that give the date and the moment (UTC); tests set them.

    In demo mode (`demo`, or DENIAL_APPEALS_DEMO=1 when `demo` is None) the model is a recorded
    client, no key is read, and each visitor works on an own temporary copy of the cases.
    """
    demo = demo_mode.wanted() if demo is None else demo
    if demo:
        # A copy's dates and the page's day count come from the same `today`: the one given
        # here, or else `demo_mode.today`.
        copies = demo_mode.Copies(today=today)
        today = today or (lambda: demo_mode.today())
        atexit.register(copies.close)
        store = demo_mode.DemoStore()
        recorded = demo_mode.RecordedClient()
        home_dir = demo_mode.current_home
    else:
        home = Path(home) if home is not None else default_home()
        store = Store(home)
        recorded = None

        def home_dir() -> Path:
            return home

    today = today or date.today
    now = now or (lambda: datetime.now(UTC))
    if demo:

        def queue_of() -> Queue:
            # A visitor's queue file is made with its copy, from queue.json: nothing adds a
            # case to a copy after, so no case folder is adopted here.
            return Queue(home_dir())

    else:
        held: list[Queue] = []
        try:
            held.append(Queue(home))
            queue_view.adopt(store, held[0])  # each case folder with no item gets one
        except QUEUE_ERRORS:
            pass  # the app starts; the queue page says the reason when it cannot read the queue

        def queue_of() -> Queue:
            if not held:
                held.append(Queue(home))  # raises again while the queue stays unreadable
            return held[0]

    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["demo"] = demo
    templates.env.globals["demo_banner"] = demo_mode.BANNER
    templates.env.globals["demo_prepared"] = demo_mode.PREPARED
    for name, function in (
        ("money", queue_view.money),
        ("chance_text", queue_view.chance),
        ("days_left", queue_view.days_left),
        ("cost_text", queue_view.cost),
        ("dollars", queue_view.dollars),
    ):
        templates.env.globals[name] = function
    templates.env.globals["state_words"] = queue_view.STATE_WORDS

    def queue_now() -> dict:
        """The queue's settings for the page: the token only as set or not set."""
        found = settings.queue_settings(home_dir())
        return {
            "ehr_url": found["ehr_url"],
            "token_set": bool(found["ehr_token"]),
            "daily_limit_usd": found["daily_limit_usd"],
        }

    templates.env.globals["queue_now"] = queue_now
    templates.env.globals["key_problem"] = lambda: (
        None if demo else settings.key_problem(home_dir())
    )

    @asynccontextmanager
    async def lifespan(_app):
        # A server's start: the case folders written since the app was built get their items.
        if not demo:
            try:
                queue_view.adopt_new(store, queue_of())
            except QUEUE_ERRORS:
                pass  # the queue page says the reason when it cannot read the queue
        yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    if demo:

        def refuse(scope, title=demo_mode.REFUSED_TITLE, text=demo_mode.REFUSED_TEXT, status=403):
            page = templates.TemplateResponse(
                Request(scope),
                "demo_refused.html",
                {"title": title, "text": text},
                status_code=status,
            )
            return page

        app.state.demo_copies = copies
        app.add_middleware(demo_mode.Visitors, copies=copies, refuse=refuse)
    app.add_middleware(Guard, allowed_hosts=allowed_hosts)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    def render(request: Request, name: str, status: int = 200, **context):
        return templates.TemplateResponse(request, name, context, status_code=status)

    def not_found(request: Request):
        return render(request, "not_found.html", 404)

    def tab_of(name: str) -> str:
        return queue_view.tab_key(name) or queue_view.DEFAULT_TAB

    def listed_queue() -> Queue:
        """The queue a listing reads: a case folder added since the start gets its item first."""
        queue = queue_of()
        if not demo:
            queue_view.adopt_new(store, queue)
        return queue

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, tab: str = queue_view.DEFAULT_TAB, page: str = "1"):
        try:
            return build_index(request, tab, page)
        except QUEUE_ERRORS as problem:
            return render(
                request, "queue_error.html", 503, error=f"The queue could not be read: {problem}"
            )

    def build_index(request: Request, tab: str, page: str):
        tab = tab_of(tab)
        number = int(page) if page.isdigit() and 0 < int(page) < 10**6 else 1
        queue = listed_queue()
        states = queue_view.TAB_STATES[tab]
        day = today()
        offset = (number - 1) * queue_view.PAGE_SIZE
        shown = queue.page(states, day, offset, queue_view.PAGE_SIZE)
        # The letter's approval is the truth: put each shown item right before anything is counted.
        items = [queue_view.reconcile(store, queue, item) for item in shown]
        items = [i for i in items if i.state in states]
        counts = queue.counts()
        tabs = [(k, label, sum(counts[s] for s in st)) for k, label, st in queue_view.TABS]
        total = sum(counts[s] for s in states)
        limit = settings.queue_settings(home_dir())["daily_limit_usd"]
        spent = queue.spent(day)
        summary = {
            "waiting": counts[queue_db.REVIEW],
            "at_stake": queue.at_stake_cents(queue_view.OPEN_STATES),
            "due": queue.due(queue_view.OPEN_STATES, day, queue_view.URGENT_DAYS),
            "days": queue_view.URGENT_DAYS,
            "spent": spent,
            "limit": limit,
            "limit_reached": spent >= limit,
            "preparing": queue_view.lease_is_live(queue, now()),
            "key_set": demo or settings.api_key(home_dir()) is not None,
        }
        return render(
            request,
            "index.html",
            items=items,
            groups=queue_view.groups(items, day),
            long_date=margin.long_date,
            tabs=tabs,
            tab=tab,
            today=day,
            summary=summary,
            page=number,
            has_next=offset + len(shown) < total,
            nothing=sum(counts.values()) == 0,
        )

    @app.get("/queue.csv")
    def queue_csv(tab: str = queue_view.DEFAULT_TAB):
        tab = queue_view.tab_key(tab)
        if tab is None:
            return PlainTextResponse("Unknown tab.", status_code=400)
        try:
            queue = listed_queue()
            items = queue_view.every_item(queue, queue_view.TAB_STATES[tab], today())
            items = [queue_view.reconcile(store, queue, i) for i in items]
        except queue_view.TooMany as problem:
            return PlainTextResponse(str(problem), status_code=413)
        except QUEUE_ERRORS as problem:
            return PlainTextResponse(f"The queue could not be read: {problem}", status_code=503)
        items = [i for i in items if i.state in queue_view.TAB_STATES[tab]]
        return Response(
            queue_view.csv_text(items),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="queue-{tab}.csv"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/cases/new", response_class=HTMLResponse)
    def new_form(request: Request):
        return render(request, "new_case.html", ages=AGE_RANGES, values={}, error=None)

    @app.post("/cases/new")
    def create(
        request: Request,
        member_name: str = Form(""),
        plan_name: str = Form(""),
        claim_number: str = Form(""),
        service: str = Form(""),
        age_range: str = Form(""),
    ):
        values = {
            "member_name": member_name,
            "plan_name": plan_name,
            "claim_number": claim_number,
            "service": service,
            "age_range": age_range,
        }
        try:
            case_id = store.new_case(values)
        except Refused as error:
            return render(
                request, "new_case.html", 400, ages=AGE_RANGES, values=values, error=str(error)
            )
        try:
            queue_of().add(
                queue_db.Item(
                    case_id=case_id,
                    state=queue_db.NEEDS_PERSON,
                    source="hand",
                    payer=plan_name.strip(),
                    claim_number=claim_number.strip(),
                    member_name=member_name.strip(),
                    service=service.strip(),
                )
            )
        except QUEUE_ERRORS:
            pass  # the case is kept; the next start or the case page gives it an item
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    def get_case(case_id: str):
        try:
            return store.case(case_id)
        except Refused:
            return None

    def log_of(case_id: str) -> Path:
        return store.path(case_id, "approval.log")

    def letter_of(case_id: str) -> Path:
        return store.path(case_id, "letter.txt")

    def read_json(case_id: str, relative: str):
        data = store.read_file(case_id, relative)
        try:
            return json.loads(data) if data is not None else None
        except ValueError:
            return None

    def letter_state(case_id: str):
        """The letter's text, its SHA-256, its state and a log error (the state is None then)."""
        data = store.read_file(case_id, "letter.txt")
        if data is None:
            return None, None, None, None
        shown = data.decode("utf-8", errors="replace")
        try:
            return (
                shown,
                approve.sha256(data),
                approve.status(letter_of(case_id), log_of(case_id)),
                None,
            )
        except (approve.LogError, OSError) as error:
            return shown, approve.sha256(data), None, str(error)

    def current_item(case_id: str, case: dict | None = None):
        """The case's item; one is made for a case folder that has none."""
        queue = queue_of()
        item = queue.get(case_id)
        if item is None:
            case = case or get_case(case_id)
            if case is not None:
                queue.add(queue_view.item_for_case(store, case))
                item = queue.get(case_id)
        return item

    def hand_letter_moves() -> list[tuple[str, str]]:
        return [(s, queue_db.REVIEW) for s in queue_view.HAND_LETTER_FROM]

    def settle(case_id: str, moves: list[tuple[str, str]]) -> str | None:
        """Move the item by the first (from, to) whose `from` is its state; the reason it failed.

        The letter is already saved when this runs: a failure here leaves the item as it was,
        and the next time the case page opens `reconcile` puts the item right.
        """
        try:
            item = queue_of().get(case_id)
            if item is None:
                return None
            for source, target in moves:
                if item.state == source:
                    queue_of().move(case_id, source, target)
                    break
        except QUEUE_ERRORS as problem:
            return f"The letter was saved, but the queue did not change: {problem}"
        return None

    def changed_since(request: Request, case_id: str, shown: str, values=None):
        """The page that refuses an action on an item that is no longer in the state it showed."""
        try:
            item = current_item(case_id)
        except QUEUE_ERRORS as problem:
            return case_page(request, case_id, f"The queue could not be read: {problem}", 400)
        if item is None or item.state != shown:
            now_is = (
                queue_view.STATE_WORDS.get(item.state, item.state) if item else "not in the queue"
            )
            reason = f'Nothing was done: this item is now "{now_is}", not what you were shown.'
            return case_page(request, case_id, reason, 409, values=values or {})
        return None

    def case_page(request: Request, case_id: str, error=None, status: int = 200, **extra):
        case = get_case(case_id)
        if case is None:
            return not_found(request)
        recommendation = read_json(case_id, "recommendation.json")
        notes = read_json(case_id, "letter.json")
        recommended = notes.get("recommended", []) if isinstance(notes, dict) else []
        item, next_id = None, None
        try:
            item = current_item(case_id, case)
            if item is not None:
                item = queue_view.reconcile(store, queue_of(), item)
                for other in queue_of().page([queue_db.REVIEW], today(), 0, 2):
                    if other.case_id != case_id:
                        next_id = other.case_id
                        break
        except QUEUE_ERRORS as problem:
            error = error or f"The queue could not be read: {problem}"
        facts = read_json(case_id, "letter_facts.json")
        # The reconcile above may have changed the state, so the letter is read again after it.
        letter, letter_sha, letter_status, log_error = letter_state(case_id)
        context = {
            "item": item,
            "next_id": next_id,
            "today": today(),
            "facts": facts if isinstance(facts, dict) else {},
            "values": {},
            "age_ranges": AGE_RANGES,
            "case": case,
            "documents": store.documents(case_id),
            "texts": store.texts(case_id),
            "error": error,
            "key_set": demo or settings.api_key(home_dir()) is not None,
            "recommendation": recommendation if isinstance(recommendation, dict) else None,
            "words": steps.ANSWER_WORDS,
            "labels": steps.FACT_LABELS,
            "measured_on": steps.MEASURED_ON,
            "letter": letter,
            "letter_sha": letter_sha,
            "blocks": margin.blocks(
                letter,
                store.texts(case_id),
                notes.get("claims") if isinstance(notes, dict) else None,
                facts.get("document") if isinstance(facts, dict) else None,
            )
            if letter is not None
            else [],
            "long_date": margin.long_date,
            "doc_title": lambda name: margin.title(
                name, facts.get("document") if isinstance(facts, dict) else None
            ),
            "letter_status": letter_status,
            "log_error": log_error,
            "ready": letter_status == approve.READY,
            "recommended": recommended if isinstance(recommended, list) else [],
            "missing": [],
            "message": None,
        }
        context.update(extra)
        return render(request, "case.html", status, **context)

    def usable_client(request: Request, case_id: str, need_sender: bool = False):
        """The model client, or the page that says what is missing (and no model is called)."""
        if recorded is not None:
            # The demo reads no key and builds no client of the SDK.
            if need_sender and settings.sender(home_dir()) is None:
                return None, case_page(request, case_id, steps.NO_SENDER, 400)
            return recorded, None
        key = settings.api_key(home_dir())
        reason = None
        if key is None:
            reason = steps.NO_KEY
        elif need_sender and settings.sender(home_dir()) is None:
            reason = steps.NO_SENDER
        if reason is not None:
            return None, case_page(request, case_id, reason, 400)
        return (model if model is not None else llm_client.make(key)), None

    @app.get("/cases/{case_id}", response_class=HTMLResponse)
    def show(request: Request, case_id: str):
        return case_page(request, case_id)

    @app.post("/cases/{case_id}/documents")
    async def add_document(request: Request, case_id: str):
        if get_case(case_id) is None:
            return not_found(request)
        # A body the parser cannot read, or one with more files or fields, is a 400 from Starlette.
        try:
            form = await request.form(max_files=MAX_FILES_AT_ONCE, max_fields=20)
        except ClientDisconnect:
            # The guard cut the body off at its limit and has already answered 413.
            return PlainTextResponse("The request is too large.", status_code=413)
        # The page's field is `file`; a client that names it otherwise sends its files all the same.
        files = [v for _, v in form.multi_items() if isinstance(v, StarletteUpload)]
        if not files:
            return case_page(request, case_id, "Choose a file to add.", 400)
        uploads = [(f.filename or "", await f.read(MAX_DOCUMENT_BYTES + 1)) for f in files]

        def work():
            """Read each document and keep it with its text; in a thread, as a read can be long.

            The documents before one that fails stay; the page names the one that failed.
            """
            for filename, data in uploads:
                name = store.clean_name(filename)
                if len(data) > MAX_DOCUMENT_BYTES:
                    raise Refused(f"{name}: the file is too large.")
                if name in store.documents(case_id):
                    raise Refused(f"{name}: a document with this name is already there.")
                chosen, page = usable_client(request, case_id)
                if page is not None:
                    return page
                try:
                    text = steps.read(chosen, name, data)
                except steps.StepFailed as error:
                    return case_page(request, case_id, f"{name}: {error}", 400)
                store.add_read_document(case_id, name, data, text)
            return RedirectResponse(f"/cases/{case_id}", status_code=303)

        try:
            return await run_in_threadpool(work)
        except Refused as error:
            return case_page(request, case_id, str(error), 400)

    @app.post("/cases/{case_id}/recommendation")
    def recommendation(request: Request, case_id: str):
        case = get_case(case_id)
        if case is None:
            return not_found(request)
        chosen, page = usable_client(request, case_id)
        if page is not None:
            return page
        try:
            answer = steps.recommend(chosen, case, store.texts(case_id))
            store.write_file(case_id, "recommendation.json", json.dumps(answer).encode())
        except (steps.StepFailed, Refused, OSError) as error:
            return case_page(request, case_id, str(error), 400)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.post("/cases/{case_id}/letter")
    def write_letter(request: Request, case_id: str, state: str = Form("")):
        case = get_case(case_id)
        if case is None:
            return not_found(request)
        if state:  # the page names the state it showed; a client that does not is not held to it
            stale = changed_since(request, case_id, state)
            if stale is not None:
                return stale
        chosen, page = usable_client(request, case_id, need_sender=True)
        if page is not None:
            return page
        try:
            drafted, text = steps.write_letter(
                chosen, case, store.texts(case_id), settings.sender(home_dir())
            )
            if drafted.missing:
                return case_page(
                    request,
                    case_id,
                    "No letter was written: documents are missing.",
                    200,
                    missing=drafted.missing,
                )
            notes = steps.letter_notes(drafted)
            store.write_file(case_id, "letter.json", json.dumps(notes).encode())
            store.write_file(case_id, "letter.txt", text.encode("utf-8"))
            approve.edited(letter_of(case_id), log_of(case_id))
        except steps.StepFailed as error:
            return case_page(request, case_id, str(error), 400)
        except (Refused, approve.LogError, OSError) as error:
            return case_page(request, case_id, f"The letter was not saved: {error}", 400)
        problem = settle(case_id, [(queue_db.APPROVED, queue_db.REVIEW)] + hand_letter_moves())
        if problem:
            return case_page(request, case_id, problem, 400)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.post("/cases/{case_id}/letter/edit")
    def edit_letter(request: Request, case_id: str, text: str = Form("")):
        if get_case(case_id) is None:
            return not_found(request)
        if store.read_file(case_id, "letter.txt") is None:
            return case_page(request, case_id, "There is no letter to edit yet.", 400)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() or "\x00" in text:
            return case_page(request, case_id, "The letter cannot be empty.", 400)
        try:
            store.write_file(case_id, "letter.txt", text.encode("utf-8"))
            approve.edited(letter_of(case_id), log_of(case_id))
        except (Refused, approve.LogError, OSError) as error:
            return case_page(request, case_id, f"The edit was not saved: {error}", 400)
        problem = settle(case_id, [(queue_db.APPROVED, queue_db.REVIEW)])
        if problem:
            return case_page(request, case_id, problem, 400)
        return case_page(request, case_id, message=EDIT_NOTICE)

    @app.post("/cases/{case_id}/letter/approve")
    def approve_letter(
        request: Request,
        case_id: str,
        sha256: str = Form(""),
        by: str = Form(""),
        confirm: str = Form(""),
    ):
        if get_case(case_id) is None:
            return not_found(request)
        if store.read_file(case_id, "letter.txt") is None:
            return case_page(request, case_id, "There is no letter to approve yet.", 400)
        if confirm != "yes":
            return case_page(request, case_id, "Tick the box to say you have read the letter.", 400)
        if not by.strip():
            return case_page(request, case_id, "Write your name to approve.", 400)
        try:
            approve.approve(letter_of(case_id), log_of(case_id), by, sha256)
        except approve.NotApproved as error:
            return case_page(
                request, case_id, f"Not approved: {error}. Read the letter as it is now.", 400
            )
        except (approve.LogError, OSError) as error:
            return case_page(request, case_id, f"Not approved: {error}", 400)
        problem = settle(case_id, [(s, queue_db.APPROVED) for s in queue_view.LETTERED_STATES])
        if problem:
            return case_page(request, case_id, problem, 400)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    COLUMN_OF_FIELD = {
        "member_name": "member_name",
        "plan_name": "payer",
        "claim_number": "claim_number",
        "service": "service",
    }

    def save_fields(case_id: str, given: dict) -> None:
        """Keep the fields given in the case and in its item; Refused when one is not allowed."""
        store.set_fields(case_id, given)
        changes = {col: given[f].strip() for f, col in COLUMN_OF_FIELD.items() if f in given}
        if changes:
            queue_of().set(case_id, **changes)

    def typed(**fields) -> dict:
        return {k: v for k, v in fields.items() if v is not None}

    @app.post("/cases/{case_id}/fields")
    def correct_fields(
        request: Request,
        case_id: str,
        member_name: str | None = Form(None),
        plan_name: str | None = Form(None),
        claim_number: str | None = Form(None),
        service: str | None = Form(None),
        age_range: str | None = Form(None),
    ):
        if get_case(case_id) is None:
            return not_found(request)
        given = typed(
            member_name=member_name,
            plan_name=plan_name,
            claim_number=claim_number,
            service=service,
            age_range=age_range,
        )
        try:
            save_fields(case_id, given)
        except (Refused, *QUEUE_ERRORS) as error:
            return case_page(request, case_id, str(error), 400, values=given)
        message = "The details were saved."
        if store.read_file(case_id, "letter.txt") is not None:
            message += " The letter is not changed: write it again if the correction matters."
        return case_page(request, case_id, message=message)

    @app.post("/cases/{case_id}/prepare")
    def prepare(
        request: Request,
        case_id: str,
        state: str = Form(""),
        member_name: str | None = Form(None),
        plan_name: str | None = Form(None),
        claim_number: str | None = Form(None),
        service: str | None = Form(None),
        age_range: str | None = Form(None),
    ):
        if get_case(case_id) is None:
            return not_found(request)
        given = typed(
            member_name=member_name,
            plan_name=plan_name,
            claim_number=claim_number,
            service=service,
            age_range=age_range,
        )
        stale = changed_since(
            request, case_id, state if state == queue_db.NEEDS_PERSON else "", given
        )
        if stale is not None:
            return stale
        try:
            save_fields(case_id, given)
            moved = queue_of().move(
                case_id, queue_db.NEEDS_PERSON, queue_db.ARRIVED, attempts=0, note=""
            )
        except (Refused, *QUEUE_ERRORS) as error:
            return case_page(request, case_id, str(error), 400, values=given)
        if not moved:
            return case_page(request, case_id, CHANGED, 409, values=given)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.post("/cases/{case_id}/close")
    def close(request: Request, case_id: str, state: str = Form(""), reason: str = Form("")):
        if get_case(case_id) is None:
            return not_found(request)
        reason = reason.strip()
        if state == queue_db.APPROVED:
            return case_page(request, case_id, "An approved item cannot be closed.", 400)
        stale = changed_since(request, case_id, state if state in queue_db.STATES else "")
        if stale is not None:
            return stale
        if not reason:
            return case_page(request, case_id, "Write the reason for closing it.", 400)
        if len(reason) > MAX_REASON_CHARS or "\x00" in reason:
            return case_page(request, case_id, "The reason is too long.", 400)
        try:
            moved = queue_of().move(case_id, state, queue_db.CLOSED, note=reason, attempts=0)
        except QUEUE_ERRORS as error:
            return case_page(request, case_id, f"It was not closed: {error}", 400)
        if not moved:
            return case_page(request, case_id, CHANGED, 409)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.post("/cases/{case_id}/reopen")
    def reopen(request: Request, case_id: str, state: str = Form("")):
        if get_case(case_id) is None:
            return not_found(request)
        stale = changed_since(request, case_id, state if state == queue_db.CLOSED else "")
        if stale is not None:
            return stale
        try:
            item = queue_of().get(case_id)
            before = item.note if item else ""
            note = f"Reopened by a person. It was closed: {before}" if before else "Reopened."
            moved = queue_of().move(
                case_id, queue_db.CLOSED, queue_db.NEEDS_PERSON, note=note, attempts=0
            )
        except QUEUE_ERRORS as error:
            return case_page(request, case_id, f"It was not reopened: {error}", 400)
        if not moved:
            return case_page(request, case_id, CHANGED, 409)
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    def approved(case_id: str):
        """The approved bytes, or None while the letter is a draft or the log cannot be read."""
        try:
            return approve.approved_bytes(letter_of(case_id), log_of(case_id))
        except (approve.LogError, OSError):
            return None

    def not_ready():
        return PlainTextResponse("The letter is a draft: approve it first.", status_code=409)

    @app.get("/cases/{case_id}/letter.txt")
    def download(request: Request, case_id: str):
        if get_case(case_id) is None:
            return not_found(request)
        data = approved(case_id)
        if data is None:
            return not_ready()
        return Response(
            data,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="appeal-letter.txt"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/cases/{case_id}/letter/print", response_class=HTMLResponse)
    def print_view(request: Request, case_id: str):
        case = get_case(case_id)
        if case is None:
            return not_found(request)
        data = approved(case_id)
        if data is None:
            return not_ready()
        return render(request, "print.html", case=case, letter=data.decode("utf-8", "replace"))

    @app.get("/settings", response_class=HTMLResponse)
    def show_settings(request: Request):
        return render(
            request,
            "settings.html",
            last4=settings.last4(settings.api_key(home_dir())),
            sender=settings.sender(home_dir()) or {},
            error=None,
        )

    @app.post("/settings/signer")
    def save_sender(
        request: Request,
        sender_name: str = Form(""),
        sender_role: str = Form(""),
        clinic_name: str = Form(""),
    ):
        values = {
            "sender_name": sender_name,
            "sender_role": sender_role,
            "clinic_name": clinic_name,
        }
        try:
            settings.set_sender(home_dir(), values)
        except Refused as error:
            return render(
                request,
                "settings.html",
                400,
                last4=settings.last4(settings.api_key(home_dir())),
                sender=values,
                error=str(error),
            )
        return RedirectResponse("/settings", status_code=303)

    @app.post("/settings/queue")
    def save_queue_settings(
        request: Request,
        ehr_url: str = Form(""),
        ehr_token: str = Form(""),
        daily_limit_usd: str = Form(""),
    ):
        values = {"ehr_url": ehr_url, "ehr_token": ehr_token, "daily_limit_usd": daily_limit_usd}
        try:
            settings.set_queue_settings(home_dir(), values)
        except Refused as error:
            return render(
                request,
                "settings.html",
                400,
                last4=settings.last4(settings.api_key(home_dir())),
                sender=settings.sender(home_dir()) or {},
                error=str(error),
            )
        return RedirectResponse("/settings", status_code=303)

    @app.post("/settings")
    def save_settings(request: Request, api_key: str = Form(""), key: str = Form("")):
        try:
            settings.set_api_key(home_dir(), api_key or key)
        except Refused as error:
            return render(
                request,
                "settings.html",
                400,
                last4=settings.last4(settings.api_key(home_dir())),
                sender=settings.sender(home_dir()) or {},
                error=str(error),
            )
        return RedirectResponse("/settings", status_code=303)

    return app


def __getattr__(name: str):
    """`denial_appeals.web.app:app` for a server started by name: built on first use.

    It serves the local names and `testserver`, the host Starlette's `TestClient` uses.
    """
    if name == "app":
        return create_app(allowed_hosts=[TEST_HOST])
    raise AttributeError(name)
