from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


@dataclass
class Recorded:
    path: str
    headers: dict[str, str]
    raw: bytes

    def json(self):
        return json.loads(self.raw)


@dataclass
class Stub:
    url: str
    calls: list[Recorded] = field(default_factory=list)
    status: int = 200
    reply: dict = field(default_factory=dict)


@pytest.fixture
def http_stub():
    """A throwaway local HTTP server that records requests and answers with stub.status / stub.reply."""
    holder: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            stub: Stub = holder["stub"]
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            stub.calls.append(Recorded(self.path, {k.lower(): v for k, v in self.headers.items()}, raw))
            body = json.dumps(stub.reply).encode()
            self.send_response(stub.status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    holder["stub"] = Stub(f"http://127.0.0.1:{server.server_port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield holder["stub"]
    server.shutdown()
    server.server_close()
