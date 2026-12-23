"""The engine's client for the sign-in service's internal API (issue #362).

:class:`erp_core.identity.SidecarIdentityDirectory` over an httpx mock
transport: the bearer, the endpoints and their answers, and that failures
surface as integration errors instead of empty answers. Plus the identity
database's default URL.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from erp_core import errors
from erp_core.identity import (
    SidecarIdentityDirectory,
    get_identity_directory,
    identity_database_url,
    set_identity_directory,
)

SECRET = "s3cret-internal"


class _Sidecar:
    """A fake sidecar: records requests, answers from ``routes``."""

    def __init__(self, routes: dict[tuple[str, str], tuple[int, Any]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.routes.get((request.method, request.url.path), (404, {}))
        return httpx.Response(status, json=body)


@pytest.fixture
def sidecar(monkeypatch: pytest.MonkeyPatch) -> _Sidecar:
    fake = _Sidecar({})
    real = httpx.AsyncClient

    def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(fake)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return fake


def _directory() -> SidecarIdentityDirectory:
    return SidecarIdentityDirectory("http://auth:8002/", SECRET)


def _user(user_id: UUID, email: str, *, verified: bool = False) -> dict[str, Any]:
    return {
        "id": str(user_id),
        "email": email,
        "email_verified": verified,
        "created_at": "2026-01-01T00:00:00.000Z",
        "last_sign_in_at": "2026-02-03T04:05:06.000Z",
    }


async def test_users_are_looked_up_by_id_with_the_bearer(sidecar: _Sidecar) -> None:
    known, unknown = uuid4(), uuid4()
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (
        200,
        {"users": [_user(known, "ada@example.com", verified=True)]},
    )
    found = await _directory().users([known, unknown, known])
    assert set(found) == {known}
    assert found[known].email == "ada@example.com"
    assert found[known].email_verified is True
    assert found[known].last_sign_in_at is not None
    [request] = sidecar.requests
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert str(request.url) == "http://auth:8002/internal/v1/users/lookup"
    assert sorted(json.loads(request.content)["ids"]) == sorted({str(known), str(unknown)})


async def test_a_lookup_by_email_is_lower_cased(sidecar: _Sidecar) -> None:
    user = uuid4()
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (
        200,
        {"users": [_user(user, "ada@example.com")]},
    )
    assert await _directory().find_user_id_by_email("  Ada@Example.COM ") == user
    assert json.loads(sidecar.requests[0].content) == {"email": "ada@example.com"}
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (200, {"users": []})
    assert await _directory().find_user_id_by_email("nobody@example.com") is None


async def test_an_unknown_user_is_none_and_revokes_nothing(sidecar: _Sidecar) -> None:
    user = uuid4()
    assert await _directory().user(user) is None
    assert await _directory().list_sessions(user) == []
    assert await _directory().revoke_sessions(user) == 0


async def test_sessions_come_back_newest_first(sidecar: _Sidecar) -> None:
    user, older, newer = uuid4(), uuid4(), uuid4()
    session = {
        "refreshed_at": None,
        "not_after": "2027-01-01T00:00:00.000Z",
        "ip": "10.0.0.1",
        "user_agent": "pytest",
    }
    sidecar.routes[("GET", f"/internal/v1/users/{user}/sessions")] = (
        200,
        {
            "sessions": [
                {**session, "session_id": str(older), "created_at": "2026-01-01T00:00:00Z"},
                {**session, "session_id": str(newer), "created_at": "2026-06-01T00:00:00Z"},
            ]
        },
    )
    sessions = await _directory().list_sessions(user)
    assert [item.session_id for item in sessions] == [newer, older]
    assert sessions[0].ip == "10.0.0.1"


async def test_revoking_returns_the_count(sidecar: _Sidecar) -> None:
    user = uuid4()
    sidecar.routes[("POST", f"/internal/v1/users/{user}/revoke-sessions")] = (200, {"revoked": 3})
    assert await _directory().revoke_sessions(user) == 3


@pytest.mark.parametrize("status", [401, 500, 503])
async def test_a_refusal_is_an_integration_error_not_an_empty_answer(
    sidecar: _Sidecar, status: int
) -> None:
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (status, {"code": "x"})
    with pytest.raises(errors.IntegrationError):
        await _directory().users([uuid4()])
    with pytest.raises(errors.IntegrationError):
        await _directory().find_user_id_by_email("ada@example.com")


async def test_an_unreachable_sidecar_is_an_integration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(down)}),
    )
    with pytest.raises(errors.IntegrationError, match="unreachable"):
        await _directory().user(uuid4())


async def test_no_lookup_is_sent_for_no_ids(sidecar: _Sidecar) -> None:
    assert await _directory().users([]) == {}
    assert sidecar.requests == []


def test_the_default_directory_needs_the_sidecars_url_and_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_identity_directory(None)
    try:
        monkeypatch.delenv("AUTH_INTERNAL_URL", raising=False)
        monkeypatch.setenv("AUTH_INTERNAL_SECRET", SECRET)
        with pytest.raises(errors.IntegrationError, match="not configured"):
            get_identity_directory()
        monkeypatch.setenv("AUTH_INTERNAL_URL", "http://auth:8002")
        assert isinstance(get_identity_directory(), SidecarIdentityDirectory)
    finally:
        from erp_core.testing.identity import DatabaseIdentityDirectory

        set_identity_directory(DatabaseIdentityDirectory())


@pytest.mark.parametrize(
    ("main", "expected"),
    [
        (
            "postgresql://app:pw@db:5432/justerp",
            "postgresql://app:pw@db:5432/justerp_identity",
        ),
        (
            "postgresql://app:pw@db:5432/justerp_362?sslmode=require",
            "postgresql://app:pw@db:5432/justerp_362_identity?sslmode=require",
        ),
    ],
)
def test_the_identity_database_sits_next_to_the_main_one(
    monkeypatch: pytest.MonkeyPatch, main: str, expected: str
) -> None:
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)
    assert identity_database_url(main) == expected


def test_an_explicit_identity_database_url_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDENTITY_DATABASE_URL", "postgresql://app:pw@other:5432/ids")
    assert identity_database_url("postgresql://app:pw@db:5432/justerp") == (
        "postgresql://app:pw@other:5432/ids"
    )
