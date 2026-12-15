"""start.py: a second launch must reuse the running server instead of starting a twin that
writes the same workspace."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import start  # noqa: E402


@pytest.fixture
def fake_server():
    """A local HTTP server answering /api/status with whatever `root` the test sets."""
    state = {"root": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"status": "idle", "root": state["root"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = HTTPServer((start.HOST, 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], state
    srv.shutdown()
    srv.server_close()


def test_finds_a_server_already_serving_this_folder(fake_server):
    port, state = fake_server
    state["root"] = str(start.ROOT)
    assert start.running_copy(port, span=0) == f"http://{start.HOST}:{port}"


def test_ignores_another_app_or_another_catcut_folder(fake_server):
    port, state = fake_server
    state["root"] = str(start.ROOT.parent / "another-copy")
    assert start.running_copy(port, span=0) is None


def test_a_non_http_service_on_a_busy_port_is_skipped(monkeypatch):
    import http.client

    def not_http(*a, **k):
        raise http.client.BadStatusLine("SSH-2.0-OpenSSH")
    monkeypatch.setattr(start, "port_free", lambda port: False)
    monkeypatch.setattr(start.urllib.request, "urlopen", not_http)
    assert start.running_copy(8000, 1) is None
