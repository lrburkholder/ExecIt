"""Scripted loopback HTTP peer; never forwards requests to another service."""

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread


@dataclass(frozen=True)
class Response:
    status: int
    body: object
    headers: dict = field(default_factory=dict)
    interrupt: bool = False
    hold: bool = False
    hold_after_body: bool = False


@dataclass(frozen=True)
class RecordedRequest:
    path: str
    headers: dict
    body: object


class ProtocolDouble:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self._server = None
        self._thread = None
        self.request_received = Event()
        self._release = Event()

    def __enter__(self):
        double = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    body = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    body = raw
                double.requests.append(RecordedRequest(
                    self.path, {key.lower(): value for key, value in self.headers.items()}, body))
                double.request_received.set()
                response = double.responses.pop(0) if double.responses else Response(
                    500, {"error": {"code": "unexpected_request"}})
                if response.hold:
                    double._release.wait(5)
                data = response.body if isinstance(response.body, bytes) else json.dumps(response.body).encode()
                self.send_response(response.status)
                headers = {"Content-Type": "application/json", **response.headers}
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data) + int(response.interrupt or response.hold_after_body)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                    if response.hold_after_body:
                        double._release.wait(5)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                if response.interrupt:
                    self.close_connection = True

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # Each scenario owns a server. Keep shutdown responsive between cases.
        self._thread = Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()
        return self

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_port}"

    def release(self):
        self._release.set()

    def __exit__(self, *args):
        self.release()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
