"""Two real local HTTP servers: `api` (the configured target) and `other` (a stranger)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _serve(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode()
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        status, headers, reply = self.server.routes.get(
            self.path.split("?")[0], (200, {}, None)
        )
        if reply is None:  # default: echo the request
            reply = {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
        if not isinstance(reply, (bytes, str)):
            headers = {"content-type": "application/json", **headers}
            reply = json.dumps(reply)
        data = reply.encode() if isinstance(reply, str) else reply
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _serve


def _server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    srv.routes, srv.seen = {}, []
    srv.url = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    return srv


@pytest.fixture
def api():
    srv = _server()
    yield srv
    srv.shutdown()


@pytest.fixture
def other():
    srv = _server()
    yield srv
    srv.shutdown()
