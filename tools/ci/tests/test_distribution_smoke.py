"""The smoke test of a built distribution says which step failed (issue #608).

The steps run against a small web server that stands for the stack; CI runs them
against a real one.
"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_scopes import _load_script

smoke = _load_script("distribution_smoke")

CUSTOMER = "/api/v1/resource/crm.Customer"
DELIVERIES = "/api/v1/webhooks/subscriptions/s1/deliveries"


class _Stack(ThreadingHTTPServer):
    #: What changes the answer to one path; ``None`` ends in a 503.
    instead: dict[str, Any]
    stored: bytes
    origin: str | None


class _Handler(BaseHTTPRequestHandler):
    server: _Stack

    def _answer(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.command == "PUT":
            self.server.stored = body
        answers: dict[str, Any] = {
            "/auth/sign-in/email": {},
            "/auth/token": {"token": "header.payload.signature"},
            "/api/v1/webhooks/subscriptions": {"id": "s1"},
            CUSTOMER: {"id": "c1"},
            f"{CUSTOMER}/c1/attachments/uploads": {"id": "a1", "upload_url": f"{base}/store"},
            "/store": self.server.stored,
            f"{CUSTOMER}/attachments/a1/finalize": {},
            f"{CUSTOMER}/c1/attachments": {"items": [{"download_url": f"{base}/store"}]},
            "/api/v1/m/printing/lists/render": {"batch_id": "b1"},
            "/api/v1/m/printing/batches/b1": {"status": "done", "download_url": f"{base}/print"},
            "/print": b"%PDF-1.7",
            "/api/v1/meta/theme": {},
            "/api/v1/m/printing/formats": {"id": "f1"},
            "/api/v1/m/printing/formats/f1/html": {"html": "<p style='color: #1d4f91'>"},
            DELIVERIES: {"deliveries": [{"status": "succeeded", "last_error": None}]},
            **self.server.instead,
        }
        found = answers.get(self.path)
        data = found if isinstance(found, bytes) else json.dumps(found).encode()
        self.send_response(503 if found is None else 200)
        self.send_header("Content-Length", str(len(data)))
        if self.server.origin is not None:
            self.send_header("Access-Control-Allow-Origin", self.server.origin)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _answer  # noqa: N815 -- names of http.server

    def log_message(self, *args: object) -> None:
        """No request lines in the test output."""


@pytest.fixture
def stack() -> Iterator[_Stack]:
    with _Stack(("127.0.0.1", 0), _Handler) as server:
        server.instead, server.stored = {}, b""
        server.origin = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def _use(stack: _Stack) -> None:
    smoke.use(smoke.Browser(f"http://127.0.0.1:{stack.server_port}"), "the-password")


def test_it_passes_when_everything_works(stack: _Stack) -> None:
    _use(stack)


@pytest.mark.parametrize(
    ("path", "answer", "told"),
    [
        ("/auth/sign-in/email", None, "signing in: HTTP 503"),
        (CUSTOMER, None, "saving a customer: HTTP 503"),
        (f"{CUSTOMER}/c1/attachments/uploads", {"upload_url": "http://127.0.0.1:1/"}, "no answer"),
        ("/print", b"<html>", "it is no PDF"),
        (
            "/api/v1/m/printing/batches/b1",
            {"status": "failed", "error": "no_storage", "download_url": None},
            "printing: no_storage",
        ),
        ("/api/v1/meta/theme", None, "saving the theme: HTTP 503"),
        (
            "/api/v1/m/printing/formats/f1/html",
            {"html": "<p style='color: '>"},
            "the company's color is missing",
        ),
        (
            DELIVERIES,
            {"deliveries": [{"status": "pending", "last_error": "blocked address (private)"}]},
            "sending the webhook: blocked address",
        ),
    ],
)
def test_it_names_the_step_that_failed(stack: _Stack, path: str, answer: Any, told: str) -> None:
    stack.instead = {path: answer}
    with pytest.raises(smoke.SmokeError, match=told.replace("(", r"\(").replace(")", r"\)")):
        _use(stack)


@pytest.mark.parametrize("origin", [None, "http://other.example"])
def test_an_upload_that_a_browser_would_refuse_fails(stack: _Stack, origin: str | None) -> None:
    """A program may send it all the same, so nobody noticed."""
    stack.origin = origin
    with pytest.raises(smoke.SmokeError, match="the storage allows other origins"):
        _use(stack)


@pytest.mark.parametrize(
    "line",
    [
        "worker-1  | WARNING: erp_notifications.service: the theme is not available",
        "api-1  | ERROR:    Exception in ASGI application",
        "api-1  | Traceback (most recent call last):",
        "api-1  | WARNING: erp_core.example_secrets: are in use: AUTH_SECRET, DATABASE_URL.",
    ],
)
def test_a_warning_in_the_log_fails(line: str) -> None:
    usual = (
        "api-1  | INFO:     Application startup complete.\n"
        "worker-1  | INFO: erp_worker.main: level=WARNING, reports each ERROR: once\n"
        "api-1  | WARNING: erp_core.example_secrets: secrets from .env.example, which everybody"
        " can read, are in use: DATABASE_URL. Set your own before others can reach this server.\n"
    )
    smoke.look_for_warnings(usual)
    with pytest.raises(smoke.SmokeError, match="the log has warnings") as raised:
        smoke.look_for_warnings(f"{usual}{line}\n")
    assert str(raised.value).splitlines()[1:] == [line]


def test_a_step_that_never_ends_fails() -> None:
    with pytest.raises(smoke.SmokeError, match="printing: not done after 0 seconds"):
        smoke.wait_for("printing", lambda: None, seconds=0)


def test_the_settings_are_new_each_time_and_only_for_their_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke, "OUT", tmp_path / "smoke")
    written = []
    for _ in range(2):
        smoke.write_files("http://127.0.0.1:8080")
        env = tmp_path / "smoke" / ".env"
        assert stat.S_IMODE(env.stat().st_mode) == 0o600
        written.append(dict(line.split("=", 1) for line in env.read_text().splitlines()))
    changed = {name for name in written[0] if written[0][name] != written[1][name]}
    assert changed == {
        "AUTH_SECRET",
        "AUTH_INTERNAL_SECRET",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "JUSTERP_WEBHOOK_SECRET_KEY",
    }
