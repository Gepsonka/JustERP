"""``erp tenant create`` waits for the sign-in service and never creates a user twice (#510)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import typer
from erp_cli import tenant


class _SignIn(ThreadingHTTPServer):
    """Keeps users by id; ``losses`` says how to spoil the next answers."""

    daemon_threads = True
    users: dict[str, str]
    losses: list[str]
    calls: int


class _Handler(BaseHTTPRequestHandler):
    server: _SignIn

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls += 1
        loss = self.server.losses.pop(0) if self.server.losses else ""
        if loss == "before":
            self.close_connection = True
            return
        if loss.isdigit():
            self._answer(int(loss), {"code": "internal_error"})
            return
        if loss == "disabled":
            self._answer(503, {"code": "internal_api_disabled"})
            return
        users = self.server.users
        known = users.get(body["id"]) == body["email"]
        if not known and body["email"] in users.values():
            self._answer(409, {"code": "user_exists"})
            return
        users[body["id"]] = body["email"]
        if loss == "after":
            self.close_connection = True
            return
        self._answer(200 if known else 201, {"id": body["id"]})

    def _answer(self, status: int, payload: dict[str, object]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        """No request lines in the test output."""


@pytest.fixture
def sign_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[_SignIn]:
    monkeypatch.setattr(tenant, "SIGN_IN_WAIT_SECONDS", 2.0)
    monkeypatch.setattr(tenant, "SIGN_IN_PAUSE_SECONDS", 0.01)
    with _SignIn(("127.0.0.1", 0), _Handler) as server:
        server.users, server.losses, server.calls = {}, [], 0
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def _create(server: _SignIn) -> str:
    url = f"http://127.0.0.1:{server.server_port}"
    return tenant._create_auth_user(url, "key", "a@example.com", "Test-pw-12345678")


@pytest.mark.parametrize("losses", [["before"], ["after"], ["after", "before"], ["500", "503"]])
def test_a_lost_answer_is_asked_for_again(sign_in: _SignIn, losses: list[str]) -> None:
    attempts = len(losses) + 1
    sign_in.losses = losses
    user_id = _create(sign_in)
    assert sign_in.users == {user_id: "a@example.com"}
    assert sign_in.calls == attempts


def test_it_says_what_it_waits_for_once(
    sign_in: _SignIn, capsys: pytest.CaptureFixture[str]
) -> None:
    sign_in.losses = ["before", "before", "before"]
    _create(sign_in)
    assert capsys.readouterr().err.count("waiting for the sign-in service") == 1


def test_an_address_that_is_taken_is_no_reason_to_wait(sign_in: _SignIn) -> None:
    sign_in.users["other"] = "a@example.com"
    with pytest.raises(typer.BadParameter, match="409"):
        _create(sign_in)
    assert sign_in.calls == 1


def test_a_missing_secret_is_no_reason_to_wait(sign_in: _SignIn) -> None:
    sign_in.losses = ["disabled"]
    with pytest.raises(typer.BadParameter, match="internal_api_disabled"):
        _create(sign_in)
    assert sign_in.calls == 1


def test_the_wait_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        now[0] += seconds

    limits: list[float] = []

    def unreachable(*_: object, timeout_seconds: float) -> dict[str, object]:
        limits.append(timeout_seconds)
        now[0] += timeout_seconds
        raise tenant._NoAnswerError("cannot reach auth admin API at http://auth:8002: timed out")

    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", pause)
    monkeypatch.setattr(tenant, "_auth_request", unreachable)
    with pytest.raises(typer.BadParameter, match="timed out"):
        tenant._create_auth_user("http://auth:8002", "key", "a@example.com", "pw")
    assert now[0] <= tenant.SIGN_IN_WAIT_SECONDS == 60
    assert len(limits) > 1
    assert max(limits) == tenant.SIGN_IN_CALL_SECONDS
