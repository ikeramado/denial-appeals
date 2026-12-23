"""A small FHIR server for the tests, run in the test process on 127.0.0.1."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


class FakeFhir:
    """`respond(path, params)` answers `(status, body, headers)` or `(status, body)`."""

    def __init__(self, respond=None):
        self.respond = respond or (lambda path, params: (404, {}))
        self.log: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                parts = urlsplit(self.path)
                outer.log.append(
                    {
                        "method": self.command,
                        "path": parts.path,
                        "query": parts.query,
                        "auth": self.headers.get("Authorization"),
                        "target": self.path,
                    }
                )
                result = outer.respond(parts.path, parse_qs(parts.query))
                status, body = result[0], result[1]
                headers = result[2] if len(result) > 2 else {}
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(data)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _answer

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}/fhir"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def paths(self) -> list[str]:
        return [entry["path"] for entry in self.log]


def bundle(resources, next_url=None):
    result = {
        "resourceType": "Bundle",
        "type": "searchset",
        "entry": [{"resource": r} for r in resources],
    }
    if next_url:
        result["link"] = [{"relation": "next", "url": next_url}]
    return result


class RecordServer:
    """A test record system that takes a transaction of `PUT <type>/<id>` entries and answers the
    searches `Ehr` makes. It runs in the test process on 127.0.0.1 and keeps what it was sent."""

    def __init__(self):
        self.resources: dict[tuple[str, str], dict] = {}
        self.posts: list[dict] = []
        self.fail_with: int | None = None
        self.starting = 0  # how many looks at `metadata` answer 503 before it is ready
        self.metadata_looks = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            wbufsize = 64 * 1024  # headers and body leave in one write: no delayed-ack wait

            def _send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                size = int(self.headers.get("Content-Length") or 0)
                try:
                    sent = json.loads(self.rfile.read(size))
                except ValueError:
                    return self._send(400, {})
                if outer.fail_with:
                    return self._send(outer.fail_with, {})
                path = urlsplit(self.path).path
                outer.posts.append({"path": path, "bundle": sent})
                if path != "/fhir" or sent.get("type") != "transaction":
                    return self._send(400, {})
                for entry in sent.get("entry") or []:
                    method = entry["request"]["method"]
                    kind, _, rid = entry["request"]["url"].partition("/")
                    if method != "PUT" or entry["resource"].get("id") != rid:
                        return self._send(400, {})
                    outer.resources[(kind, rid)] = entry["resource"]
                self._send(200, {"resourceType": "Bundle", "type": "transaction-response"})

            def do_GET(self):
                parts = urlsplit(self.path)
                kind = parts.path.removeprefix("/fhir/")
                if kind == "metadata":
                    outer.metadata_looks += 1
                    if outer.starting > 0:  # still starting, as a record system just run
                        outer.starting -= 1
                        return self._send(503, {})
                    return self._send(200, {"resourceType": "CapabilityStatement"})
                params = {k: v[0] for k, v in parse_qs(parts.query).items()}
                found = [r for (k, _), r in outer.resources.items() if k == kind]
                self._send(200, bundle([r for r in found if outer.matches(r, params)]))

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/fhir"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @staticmethod
    def matches(resource: dict, params: dict) -> bool:
        for key, want in params.items():
            if key == "identifier":
                ok = any(i.get("value") == want for i in resource.get("identifier") or [])
            elif key == "family":
                ok = any(
                    str(n.get("family", "")).casefold() == want.casefold()
                    for n in resource.get("name") or []
                )
            elif key == "birthdate":
                ok = resource.get("birthDate") == want
            elif key == "patient":
                ok = (resource.get("subject") or {}).get("reference") == f"Patient/{want}"
            elif key == "category":
                ok = any(
                    c.get("code") == want
                    for cat in resource.get("category") or []
                    for c in cat.get("coding") or []
                )
            else:
                ok = True
            if not ok:
                return False
        return True

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
