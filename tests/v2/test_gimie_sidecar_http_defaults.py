"""The GIMIE sidecar's HTTP defaults: fail a dropped connect fast, retry it, never replay a read.

`tools/gimie-api/http_defaults.py` ships in the sidecar image, not the GME
package, so it is loaded from its path. Each test installs onto a private
`requests.Session` subclass; the real class in this process stays untouched.
Everything runs against a loopback server, so no network is needed.
"""

from __future__ import annotations

import importlib.util
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests
import urllib3.util.connection

_PATH = Path(__file__).resolve().parents[2] / "tools" / "gimie-api" / "http_defaults.py"
_spec = importlib.util.spec_from_file_location("gimie_sidecar_http_defaults", _PATH)
http_defaults = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(http_defaults)

CONNECT_TIMEOUT = http_defaults.DEFAULT_CONNECT_TIMEOUT_SECONDS
DEFAULT_TIMEOUT = (CONNECT_TIMEOUT, http_defaults.DEFAULT_READ_TIMEOUT_SECONDS)
CONNECT_RETRIES = http_defaults.DEFAULT_CONNECT_RETRIES
CALLER_TIMEOUT = 3
DROPPED_CONNECTS = 2


class _Handler(BaseHTTPRequestHandler):
    def _reply(self) -> None:
        self.server.hits.append(self.command)
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        time.sleep(self.server.delay)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        except OSError:
            pass  # the client already gave up (read-timeout test)

    def do_GET(self) -> None:
        self._reply()

    def do_POST(self) -> None:
        self._reply()

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    httpd.hits, httpd.delay = [], 0.0
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _session_cls(monkeypatch, **env):
    for name in (
        "GIMIE_HTTP_CONNECT_TIMEOUT_SECONDS",
        "GIMIE_HTTP_READ_TIMEOUT_SECONDS",
        "GIMIE_HTTP_CONNECT_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    class Session(requests.Session):
        pass

    return Session, http_defaults.install(Session)


def test_default_timeout_applies_unless_the_caller_sets_one(monkeypatch):
    session_cls, settings = _session_cls(monkeypatch)
    assert settings == {"timeout": DEFAULT_TIMEOUT, "connect_retries": CONNECT_RETRIES}
    session = session_cls()
    seen = []

    def send(request, **kwargs):
        seen.append(kwargs["timeout"])
        response = requests.Response()
        response.status_code, response.request = HTTPStatus.OK, request
        return response

    adapter = session.get_adapter("https://api.github.com")
    adapter.send = send
    session.get("https://api.github.com/user")
    session.post("https://api.github.com/graphql", json={}, timeout=CALLER_TIMEOUT)
    assert seen == [DEFAULT_TIMEOUT, CALLER_TIMEOUT]
    assert adapter.max_retries.connect == CONNECT_RETRIES
    assert adapter.max_retries.read == 0
    assert requests.Session.request is not session_cls.request


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_dropped_connects_are_retried_for_any_method(monkeypatch, server, method):
    session_cls, _ = _session_cls(monkeypatch)
    real_create_connection = urllib3.util.connection.create_connection
    attempts = []

    def flaky_create_connection(*args, **kwargs):
        attempts.append(args[1] if len(args) > 1 else kwargs.get("timeout"))
        if len(attempts) <= DROPPED_CONNECTS:
            raise TimeoutError  # what a dropped SYN looks like
        return real_create_connection(*args, **kwargs)

    monkeypatch.setattr(
        urllib3.util.connection,
        "create_connection",
        flaky_create_connection,
    )
    response = session_cls().request(
        method,
        f"http://127.0.0.1:{server.server_port}/graphql",
        json={},
    )
    assert response.status_code == HTTPStatus.OK
    assert len(attempts) == DROPPED_CONNECTS + 1
    assert attempts[0] == CONNECT_TIMEOUT  # not the kernel's ~2 minutes
    assert server.hits == [method]  # the request itself was sent once


def test_read_timeouts_are_not_retried(monkeypatch, server):
    session_cls, _ = _session_cls(monkeypatch, GIMIE_HTTP_READ_TIMEOUT_SECONDS="0.2")
    server.delay = 1.0
    with pytest.raises(requests.exceptions.ReadTimeout):
        session_cls().post(
            f"http://127.0.0.1:{server.server_port}/graphql",
            json={"query": "{}"},
        )
    assert server.hits == ["POST"]  # a slow GraphQL POST is not replayed


def test_install_is_idempotent(monkeypatch):
    session_cls, first = _session_cls(monkeypatch)
    wrapped = session_cls.request
    assert http_defaults.install(session_cls) is first
    assert session_cls.request is wrapped
