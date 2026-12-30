import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class FakeServer:
    """Tiny HTTP server that records requests and replies from a queue."""

    def __init__(self):
        self.requests = []
        self.responses = []  # list of (status, body_dict_or_str)
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                if server.responses:
                    status, body = server.responses.pop(0)
                else:
                    status, body = 200, {"ok": True}
                data = body if isinstance(body, (bytes, str)) else json.dumps(body)
                if isinstance(data, str):
                    data = data.encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                server.requests.append(("GET", self.path, self.headers, b""))
                self._reply()

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n)
                server.requests.append(("POST", self.path, self.headers, body))
                self._reply()

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_server():
    s = FakeServer()
    yield s
    s.close()


@pytest.fixture
def free_port():
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port  # nothing listens here -> connection refused


SECRET = "s3cr3t-T0KEN-never-log-me"


@pytest.fixture
def token_file(tmp_path):
    p = tmp_path / "token"
    p.write_text(SECRET + "\n")
    os.chmod(p, 0o600)
    return p
