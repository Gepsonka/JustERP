"""The smoke test says which step failed and what the server answered (issue #510).

Runs a copy of ``tools/ci/selfhost-smoke.sh`` against a small web server, with
a stand-in for ``docker compose``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "header.payload.signature"
OK = {
    "/": (200, "<html>"),
    "/auth/sign-in/email": (200, "{}"),
    "/auth/token": (200, f'{{"token": "{TOKEN}"}}'),
    "/api/v1/resource/crm.Customer?limit=100": (200, '{"items": [{"id": 1}]}'),
}


class _Web(ThreadingHTTPServer):
    answers: dict[str, tuple[int, str]]


class _Handler(BaseHTTPRequestHandler):
    server: _Web

    def do_GET(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        status, body = self.server.answers.get(self.path, (404, "{}"))
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self) -> None:
        self.do_GET()

    def log_message(self, *args: object) -> None:
        """No request lines in the test output."""


@pytest.fixture
def web() -> Iterator[_Web]:
    with _Web(("127.0.0.1", 0), _Handler) as server:
        server.answers = dict(OK)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def _run(tmp_path: Path, web: _Web) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "tools" / "ci" / "selfhost-smoke.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "tools" / "ci" / "selfhost-smoke.sh", script)
    (tmp_path / ".env.example").write_text("AUTH_SECRET=x\n")
    compose = tmp_path / "compose"
    compose.write_text("#!/bin/sh\ncat > /dev/null < /dev/stdin\n")
    compose.chmod(0o755)
    env = {**os.environ, "COMPOSE": str(compose), "WEB_PORT": str(web.server_port)}
    return subprocess.run(
        [str(script)],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_passes_when_every_step_answers(tmp_path: Path, web: _Web) -> None:
    result = _run(tmp_path, web)
    assert result.returncode == 0, result.stderr
    assert "read 1 sample customers" in result.stdout


@pytest.mark.parametrize(
    ("path", "answer", "message"),
    [
        ("/auth/token", (500, ""), "getting an access token: HTTP 500"),
        ("/auth/sign-in/email", (502, "bad gateway"), "signing in: HTTP 502 bad gateway"),
        ("/auth/token", (200, ""), "getting an access token: the answer is not the expected JSON"),
        (
            "/api/v1/resource/crm.Customer?limit=100",
            (401, '{"code": "unauthorized"}'),
            'reading the sample customers: HTTP 401 {"code": "unauthorized"}',
        ),
        (
            "/api/v1/resource/crm.Customer?limit=100",
            (200, '{"items": []}'),
            "the sample customers are missing",
        ),
    ],
)
def test_names_the_step_that_failed(
    tmp_path: Path, web: _Web, path: str, answer: tuple[int, str], message: str
) -> None:
    web.answers[path] = answer
    result = _run(tmp_path, web)
    assert result.returncode == 1
    assert message in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, f'{{"tokens": "{TOKEN}"}}'),
        (500, f'{{"code": "claims_unavailable", "token": "{TOKEN}"}}'),
        (500, f'{{"code": "{TOKEN}"}}'),
        (502, TOKEN),
    ],
)
def test_never_prints_an_answer_that_may_hold_a_token(
    tmp_path: Path, web: _Web, status: int, body: str
) -> None:
    web.answers["/auth/token"] = (status, body)
    result = _run(tmp_path, web)
    assert result.returncode == 1
    assert "getting an access token: " in result.stderr
    assert TOKEN not in result.stdout + result.stderr
    assert ("claims_unavailable" in result.stderr) == ("claims_unavailable" in body)
