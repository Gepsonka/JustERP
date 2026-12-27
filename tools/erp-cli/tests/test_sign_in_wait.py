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
    deletions: list[str]


class _Handler(BaseHTTPRequestHandler):
    server: _SignIn

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls += 1
        loss = self.server.losses.pop(0) if self.server.losses else ""
        if loss == "before":
            self.close_connection = True
            return
        if loss.isdigit() or loss == "disabled":
            status, code = (
                (503, "internal_api_disabled") if loss == "disabled" else (int(loss), "x")
            )
            self._answer(status, {"code": code})
            return
        users = self.server.users
        known = users.get(body["id"]) == body["email"]
        if not known and body["email"] in users.values():
            self._answer(409, {"code": "user_exists"})
            return
        users[body["id"]] = body["email"]
        if loss == "after":
            self.close_connection = True
        elif loss == "half":
            self._answer(503, {"code": "user_pending"})
        else:
            missing = 5 if loss == "cut" else 0
            self._answer(200 if known else 201, {"id": body["id"]}, missing=missing)

    def do_DELETE(self) -> None:
        user_id = self.path.rpartition("/")[2]
        self.server.deletions.append(user_id)
        if self.server.losses and self.server.losses.pop(0) == "before":
            self.close_connection = True
            return
        self.server.users.pop(user_id, None)
        self.send_response(204)
        self.end_headers()

    def _answer(self, status: int, payload: dict[str, object], *, missing: int = 0) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data) + missing))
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
        server.deletions = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def _create(server: _SignIn) -> str:
    url = f"http://127.0.0.1:{server.server_port}"
    return tenant._create_auth_user(url, "key", "a@example.com", "Test-pw-12345678")


@pytest.mark.parametrize(
    "losses", [["before"], ["after"], ["cut"], ["after", "before"], ["500", "503"]]
)
def test_a_lost_answer_is_asked_for_again(sign_in: _SignIn, losses: list[str]) -> None:
    attempts = len(losses) + 1
    sign_in.losses = losses
    user_id = _create(sign_in)
    assert sign_in.users == {user_id: "a@example.com"}
    assert sign_in.calls == attempts


def test_an_identity_without_a_password_is_asked_for_again(sign_in: _SignIn) -> None:
    """The one of a service account (issue #412)."""
    sign_in.losses = ["after"]
    url = f"http://127.0.0.1:{sign_in.server_port}"
    user_id = tenant._create_auth_user(url, "key", "shop@example.com", None)
    assert sign_in.users == {user_id: "shop@example.com"}
    assert sign_in.calls == 2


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


@pytest.mark.parametrize("spoilt", ["half", "after", "cut"])
def test_giving_up_leaves_no_account_behind(sign_in: _SignIn, spoilt: str) -> None:
    sign_in.users["other"] = "b@example.com"
    # More than fit into the wait, then the deletion loses its first answer too.
    sign_in.losses = [spoilt] * 10_000
    with pytest.raises(typer.BadParameter):
        _create(sign_in)
    assert sign_in.users == {"other": "b@example.com"}
    assert len(set(sign_in.deletions)) == 1


def test_an_address_taken_after_a_lost_request_loses_no_account(sign_in: _SignIn) -> None:
    sign_in.users["other"] = "a@example.com"
    sign_in.losses = ["before"]
    with pytest.raises(typer.BadParameter, match="409"):
        _create(sign_in)
    assert sign_in.users == {"other": "a@example.com"}
    assert sign_in.deletions == []


def test_a_lost_deletion_is_repeated(sign_in: _SignIn) -> None:
    user_id = _create(sign_in)
    sign_in.losses = ["before", "before"]
    tenant._delete_auth_user(f"http://127.0.0.1:{sign_in.server_port}", "key", user_id)
    assert sign_in.users == {}
    assert sign_in.deletions == [user_id] * 3


def test_an_account_that_cannot_be_deleted_is_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, str]] = []

    def unreachable(
        _url: str, _key: str, method: str, path: str, payload: dict[str, str] | None, **_: float
    ) -> dict[str, object]:
        asked.append((method, payload["id"] if payload else path.rpartition("/")[2]))
        raise tenant._NoAnswerError("cannot reach auth admin API")

    monkeypatch.setattr(tenant, "SIGN_IN_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(tenant, "SIGN_IN_CALL_SECONDS", 0.0)
    monkeypatch.setattr(tenant, "_auth_request", unreachable)
    with pytest.raises(typer.BadParameter, match="cannot reach"):
        tenant._create_auth_user("http://auth:8002", "s3cret", "a@example.com", "pw")
    (_, chosen_id), deletion = asked
    assert deletion == ("DELETE", chosen_id)
    warning = capsys.readouterr().err
    assert f"DELETE http://auth:8002/internal/v1/users/{chosen_id}" in warning
    assert "s3cret" not in warning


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
    # A minute for the account, then one call's time to clean up.
    assert tenant.SIGN_IN_WAIT_SECONDS == 60
    assert now[0] <= tenant.SIGN_IN_WAIT_SECONDS + tenant.SIGN_IN_CALL_SECONDS
    assert len(limits) > 1
    assert max(limits) == tenant.SIGN_IN_CALL_SECONDS
