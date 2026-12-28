"""The engine's client for the sign-in service's internal API (issue #362).

:class:`erp_core.identity.SidecarIdentityDirectory` over an httpx mock
transport: the bearer, the endpoints and their answers, and that failures
surface as integration errors instead of empty answers. Plus the identity
database's default URL.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from erp_core import errors
from erp_core.identity import (
    LOOKUP_BATCH,
    SidecarClient,
    SidecarIdentityDirectory,
    _Slot,
    close_sidecar_client,
    get_identity_directory,
    identity_database_url,
    set_identity_directory,
    sidecar_client,
    use_sidecar,
)

SECRET = "s3cret-internal"


class _Sidecar:
    """A fake sidecar: records requests, answers from ``routes``."""

    def __init__(self, routes: dict[tuple[str, str], tuple[int, Any]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.routes.get(
            (request.method, request.url.path), (404, {"code": "not_found"})
        )
        return httpx.Response(status, json=body)

    def directory(self) -> SidecarIdentityDirectory:
        """A directory whose client talks to this fake."""
        client = SidecarClient("http://auth:8002/", SECRET, transport=httpx.MockTransport(self))
        return SidecarIdentityDirectory(client)


@pytest.fixture
def sidecar() -> _Sidecar:
    return _Sidecar({})


UNKNOWN = (404, {"code": "unknown_user", "detail": "unknown user"})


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
    found = await sidecar.directory().users([known, unknown, known])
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
    assert await sidecar.directory().find_user_id_by_email("  Ada@Example.COM ") == user
    assert json.loads(sidecar.requests[0].content) == {"email": "ada@example.com"}
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (200, {"users": []})
    assert await sidecar.directory().find_user_id_by_email("nobody@example.com") is None


async def test_an_unknown_user_is_none_and_revokes_nothing(sidecar: _Sidecar) -> None:
    user = uuid4()
    for method, path in (
        ("GET", f"/internal/v1/users/{user}"),
        ("GET", f"/internal/v1/users/{user}/sessions"),
        ("POST", f"/internal/v1/users/{user}/revoke-sessions"),
    ):
        sidecar.routes[(method, path)] = UNKNOWN
    assert await sidecar.directory().user(user) is None
    assert await sidecar.directory().list_sessions(user) == []
    assert await sidecar.directory().revoke_sessions(user) == 0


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
    sessions = await sidecar.directory().list_sessions(user)
    assert [item.session_id for item in sessions] == [newer, older]
    assert sessions[0].ip == "10.0.0.1"


async def test_revoking_returns_the_count(sidecar: _Sidecar) -> None:
    user = uuid4()
    sidecar.routes[("POST", f"/internal/v1/users/{user}/revoke-sessions")] = (200, {"revoked": 3})
    assert await sidecar.directory().revoke_sessions(user) == 3


@pytest.mark.parametrize("status", [401, 500, 503])
async def test_a_refusal_is_an_integration_error_not_an_empty_answer(
    sidecar: _Sidecar, status: int
) -> None:
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (status, {"code": "x"})
    with pytest.raises(errors.IntegrationError):
        await sidecar.directory().users([uuid4()])
    with pytest.raises(errors.IntegrationError):
        await sidecar.directory().find_user_id_by_email("ada@example.com")


async def test_an_unreachable_sidecar_is_an_integration_error() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = SidecarClient("http://auth:8002", SECRET, transport=httpx.MockTransport(down))
    with pytest.raises(errors.IntegrationError, match="unreachable"):
        await SidecarIdentityDirectory(client).user(uuid4())


async def test_a_404_without_unknown_user_is_an_integration_error(sidecar: _Sidecar) -> None:
    """A wrong AUTH_INTERNAL_URL answers 404 for everything: never "no sessions"."""
    user = uuid4()
    directory = sidecar.directory()
    with pytest.raises(errors.IntegrationError):
        await directory.user(user)
    with pytest.raises(errors.IntegrationError):
        await directory.list_sessions(user)
    with pytest.raises(errors.IntegrationError):
        await directory.revoke_sessions(user)


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"users": "ada"},
        {"users": [{"id": "not-a-uuid", "email": "a@example.com", "email_verified": True}]},
        {"users": [{"id": str(uuid4()), "email_verified": True}]},
        {"users": [{"id": str(uuid4()), "email": "a@example.com", "email_verified": "yes"}]},
        {
            "users": [
                {
                    "id": str(uuid4()),
                    "email": "a@example.com",
                    "email_verified": True,
                    "last_sign_in_at": "yesterday",
                }
            ]
        },
        {"users": ["ada"]},
    ],
)
async def test_a_malformed_lookup_is_an_integration_error(
    sidecar: _Sidecar, answer: dict[str, Any]
) -> None:
    sidecar.routes[("POST", "/internal/v1/users/lookup")] = (200, answer)
    with pytest.raises(errors.IntegrationError):
        await sidecar.directory().users([uuid4()])


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"sessions": [{"session_id": "x", "created_at": "2026-01-01T00:00:00Z"}]},
        {"sessions": [{"session_id": str(uuid4()), "created_at": "soon", "not_after": "later"}]},
        {"sessions": [{"session_id": str(uuid4())}]},
        {"sessions": ["one"]},
    ],
)
async def test_a_malformed_session_list_is_an_integration_error(
    sidecar: _Sidecar, answer: dict[str, Any]
) -> None:
    user = uuid4()
    sidecar.routes[("GET", f"/internal/v1/users/{user}/sessions")] = (200, answer)
    with pytest.raises(errors.IntegrationError):
        await sidecar.directory().list_sessions(user)


@pytest.mark.parametrize("answer", [{}, {"revoked": "3"}, {"revoked": True}])
async def test_a_revocation_without_a_count_is_an_integration_error(
    sidecar: _Sidecar, answer: dict[str, Any]
) -> None:
    user = uuid4()
    sidecar.routes[("POST", f"/internal/v1/users/{user}/revoke-sessions")] = (200, answer)
    with pytest.raises(errors.IntegrationError):
        await sidecar.directory().revoke_sessions(user)


async def test_large_lookups_go_out_in_batches_of_the_sidecars_cap() -> None:
    wanted = [uuid4() for _ in range(LOOKUP_BATCH * 2 + 1)]
    batches: list[list[str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        ids = json.loads(request.content)["ids"]
        batches.append(ids)
        return httpx.Response(
            200, json={"users": [_user(UUID(i), f"{i}@example.com") for i in ids]}
        )

    client = SidecarClient("http://auth:8002", SECRET, transport=httpx.MockTransport(answer))
    found = await SidecarIdentityDirectory(client).users(wanted)

    assert set(found) == set(wanted)
    assert [len(batch) for batch in batches] == [LOOKUP_BATCH, LOOKUP_BATCH, 1]
    assert sorted(i for batch in batches for i in batch) == sorted(str(u) for u in wanted)


async def test_one_connection_pool_serves_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[httpx.AsyncClient] = []
    real = httpx.AsyncClient

    def counting(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        opened.append(real(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(httpx, "AsyncClient", counting)
    sidecar = _Sidecar({("POST", "/internal/v1/users/lookup"): (200, {"users": []})})
    directory = sidecar.directory()
    for _ in range(3):
        await directory.users([uuid4()])
    assert len(sidecar.requests) == 3
    assert len(opened) == 1


async def test_idle_connections_expire_before_the_sidecar_closes_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Limits] = []
    real = httpx.AsyncClient

    def recording(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        seen.append(kwargs["limits"])
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", recording)
    sidecar = _Sidecar({("POST", "/internal/v1/users/lookup"): (200, {"users": []})})
    await sidecar.directory().users([uuid4()])
    [limits] = seen
    assert limits.keepalive_expiry is not None
    assert limits.keepalive_expiry < 5, "Node closes idle connections after 5 s"
    assert limits.max_connections == 100


async def test_a_closed_client_closes_its_pool_and_can_be_used_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[httpx.AsyncClient] = []
    real = httpx.AsyncClient

    def recording(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        opened.append(real(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(httpx, "AsyncClient", recording)
    sidecar = _Sidecar({("POST", "/internal/v1/users/lookup"): (200, {"users": []})})
    transport = httpx.MockTransport(sidecar)
    client = SidecarClient("http://auth:8002", SECRET, transport=transport)
    monkeypatch.setattr(_Slot, "client", client)
    await client.request("POST", "/users/lookup", {"ids": []})
    await close_sidecar_client()
    assert opened[0].is_closed
    await client.request("POST", "/users/lookup", {"ids": []})
    assert len(opened) == 2
    await client.aclose()


async def test_use_sidecar_overrides_the_directory_for_the_block_only() -> None:
    before = get_identity_directory()
    async with use_sidecar("http://other:8002", SECRET):
        assert isinstance(get_identity_directory(), SidecarIdentityDirectory)
    assert get_identity_directory() is before


async def test_an_exception_inside_the_block_ends_it_too(monkeypatch: pytest.MonkeyPatch) -> None:
    before = get_identity_directory()
    closed: list[SidecarClient] = []
    close = SidecarClient.aclose

    async def closing(self: SidecarClient) -> None:
        closed.append(self)
        await close(self)

    monkeypatch.setattr(SidecarClient, "aclose", closing)
    with pytest.raises(LookupError):
        async with use_sidecar("http://other:8002", SECRET):
            raise LookupError
    assert get_identity_directory() is before
    assert len(closed) == 1


async def test_overlapping_blocks_each_ask_their_own_sidecar() -> None:
    """The first to end must not take the second one's, nor leave its own behind (#397)."""
    before = get_identity_directory()
    first_is_in, second_is_in, first_is_out = (asyncio.Event() for _ in range(3))

    async def first() -> None:
        async with use_sidecar("http://first:8002", SECRET):
            mine = get_identity_directory()
            first_is_in.set()
            await second_is_in.wait()
            assert get_identity_directory() is mine
        assert get_identity_directory() is before
        first_is_out.set()

    async def second() -> None:
        await first_is_in.wait()
        assert get_identity_directory() is before
        async with use_sidecar("http://second:8002", SECRET):
            mine = get_identity_directory()
            second_is_in.set()
            await first_is_out.wait()
            assert get_identity_directory() is mine

    await asyncio.gather(first(), second())
    assert get_identity_directory() is before


async def test_no_lookup_is_sent_for_no_ids(sidecar: _Sidecar) -> None:
    assert await sidecar.directory().users([]) == {}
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
        directory = get_identity_directory()
        assert isinstance(directory, SidecarIdentityDirectory)
        # Built once: the same directory and client on every call.
        assert get_identity_directory() is directory
        assert sidecar_client() is sidecar_client()
        monkeypatch.setenv("AUTH_INTERNAL_SECRET", "rotated")
        assert get_identity_directory() is not directory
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
