"""The engine's internal token-claims endpoint for the sign-in service (issue #362).

``GET /internal/v1/token-claims/{user_id}`` answers
:func:`erp_core.kernel.claims.token_claims` (its rules are tested in the
kernel suite) behind the shared ``AUTH_INTERNAL_SECRET``: refused while the
secret is unset, refused with a wrong one, never in the OpenAPI document.

It is served on an internal listener of its own (``ENGINE_INTERNAL_PORT``),
never by the public app; a port that cannot be bound fails the startup.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from erp_api import main
from erp_api.internal import create_internal_app, start_internal_listener
from erp_api.main import create_app
from erp_api.realtime import hub
from erp_api.settings import ApiSettings
from erp_core import db
from erp_core.identity import close_sidecar_client
from fastapi import FastAPI

SECRET = "internal-secret-362"
HOST = "127.0.0.1"


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    """A real HTTP client against a running internal listener on a free port."""
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", SECRET)
    listener = await start_internal_listener(HOST, 0)
    try:
        async with httpx.AsyncClient(base_url=f"http://{HOST}:{listener.port}") as http:
            yield http
    finally:
        await listener.stop()
        await db.close_pool()


@pytest.fixture
def taken_port() -> Iterator[int]:
    """A port another socket already listens on."""
    with socket.create_server((HOST, 0)) as holder:
        yield int(holder.getsockname()[1])


def _path() -> str:
    return f"/internal/v1/token-claims/{uuid.uuid4()}"


async def test_claims_are_refused_while_the_secret_is_unset(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUTH_INTERNAL_SECRET")
    response = await client.get(_path(), headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503


@pytest.mark.parametrize(
    "header",
    [None, "Bearer wrong", f"Basic {SECRET}", f"Bearer {SECRET}x", SECRET],
)
async def test_claims_need_the_shared_secret(client: httpx.AsyncClient, header: str | None) -> None:
    headers = {"Authorization": header} if header is not None else {}
    response = await client.get(_path(), headers=headers)
    assert response.status_code == 401


@pytest.mark.db
async def test_claims_are_served_with_the_secret(client: httpx.AsyncClient) -> None:
    response = await client.get(_path(), headers={"Authorization": f"Bearer {SECRET}"})
    assert response.status_code == 200, response.text
    # A stranger holds no membership: a token without a tenant.
    assert response.json() == {"principal_type": "user", "roles": [], "platform_admin": False}


async def test_the_public_app_does_not_serve_the_internal_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", SECRET)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get(_path(), headers={"Authorization": f"Bearer {SECRET}"})
    assert response.status_code == 404


def test_neither_app_documents_the_internal_endpoint() -> None:
    assert create_internal_app().openapi_url is None
    assert not [path for path in create_app().openapi()["paths"] if path.startswith("/internal")]


async def test_a_taken_port_is_a_startup_error(taken_port: int) -> None:
    with pytest.raises(RuntimeError, match="cannot listen on"):
        await start_internal_listener(HOST, taken_port)


async def test_the_api_refuses_to_start_when_the_internal_port_is_taken(taken_port: int) -> None:
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=taken_port))
    with pytest.raises(RuntimeError, match="ENGINE_INTERNAL_PORT"):
        async with app.router.lifespan_context(app):
            pytest.fail("the API started without its internal listener")


async def test_more_than_one_worker_process_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr("multiprocessing.parent_process", object)
    with pytest.raises(RuntimeError, match="single API worker"):
        await start_internal_listener(HOST, 0)


async def test_stopping_the_listener_frees_the_port() -> None:
    listener = await start_internal_listener(HOST, 0)
    await listener.stop()
    with socket.create_server((HOST, listener.port)):
        pass


@pytest.mark.db
async def test_the_api_lifespan_runs_the_internal_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", SECRET)
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=0))
    async with app.router.lifespan_context(app):
        port = app.state.internal_listener.port
        async with httpx.AsyncClient(base_url=f"http://{HOST}:{port}") as http:
            response = await http.get(_path(), headers={"Authorization": f"Bearer {SECRET}"})
        assert response.status_code == 200, response.text
    with socket.create_server((HOST, port)):
        pass


UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")


def _logging_state() -> dict[str, tuple[list[logging.Handler], int, bool, bool]]:
    loggers = {name: logging.getLogger(name) for name in UVICORN_LOGGERS}
    return {
        name: (list(logger.handlers), logger.level, logger.propagate, logger.disabled)
        for name, logger in loggers.items()
    }


async def test_the_listener_leaves_the_public_servers_logging_alone() -> None:
    """The uvicorn loggers are process-wide: the public API must keep its access log."""
    access = logging.getLogger("uvicorn.access")
    handler = logging.NullHandler()
    access.addHandler(handler)
    try:
        before = _logging_state()
        listener = await start_internal_listener(HOST, 0)
        try:
            assert _logging_state() == before
        finally:
            await listener.stop()
        assert _logging_state() == before
        assert handler in access.handlers
    finally:
        access.removeHandler(handler)


@pytest.mark.db
async def test_shutdown_stops_the_listener_before_the_pool_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=0))
    port = 0
    closed: list[str] = []
    close_pool, close_sidecar = db.close_pool, close_sidecar_client

    async def closing_pool() -> None:
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection((HOST, port), timeout=1).close()
        closed.append("pool")
        await close_pool()

    async def closing_sidecar() -> None:
        closed.append("sidecar client")
        await close_sidecar()

    monkeypatch.setattr(db, "close_pool", closing_pool)
    monkeypatch.setattr(main, "close_sidecar_client", closing_sidecar)
    async with app.router.lifespan_context(app):
        port = app.state.internal_listener.port
    assert closed == ["sidecar client", "pool"]


@pytest.mark.db
async def test_the_pool_closes_even_if_the_sidecar_client_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[str] = []
    close_pool = db.close_pool

    async def closing_pool() -> None:
        closed.append("pool")
        await close_pool()

    async def failing_sidecar() -> None:
        raise OSError("the connection is gone already")

    monkeypatch.setattr(db, "close_pool", closing_pool)
    monkeypatch.setattr(main, "close_sidecar_client", failing_sidecar)
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=0))
    with pytest.raises(OSError, match="gone already"):
        async with app.router.lifespan_context(app):
            pass
    assert closed == ["pool"]


async def test_a_startup_that_fails_partway_leaves_nothing_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=0))
    closed: list[str] = []

    async def no_pool() -> None:
        raise OSError("no database")

    async def closing_pool() -> None:
        closed.append("pool")

    async def closing_sidecar() -> None:
        closed.append("sidecar client")

    monkeypatch.setattr(db, "get_pool", no_pool)
    monkeypatch.setattr(db, "close_pool", closing_pool)
    monkeypatch.setattr(main, "close_sidecar_client", closing_sidecar)
    with pytest.raises(OSError, match="no database"):
        async with app.router.lifespan_context(app):
            pytest.fail("the API started without a database")
    assert closed == ["sidecar client", "pool"]
    # The internal listener was up already; its port is free again.
    with socket.create_server((HOST, app.state.internal_listener.port)):
        pass


@pytest.mark.db
async def test_a_failing_hub_leaves_no_listener_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(ApiSettings(engine_internal_host=HOST, engine_internal_port=0))
    before = asyncio.all_tasks()

    async def no_hub(_hub: object) -> None:
        raise OSError("no hub")

    monkeypatch.setattr(type(hub), "start", no_hub)
    with pytest.raises(OSError, match="no hub"):
        async with app.router.lifespan_context(app):
            pytest.fail("the API started without its hub")
    assert {task for task in asyncio.all_tasks() - before if not task.done()} == set()


async def _health(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.get("/health")


async def test_health_fails_once_the_internal_listener_has_ended(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without it no token can be made, so the API is of no use (issue #397)."""
    app = create_app()
    listener = await start_internal_listener(HOST, 0)
    app.state.internal_listener = listener
    assert (await _health(app)).status_code == 200
    with caplog.at_level(logging.CRITICAL, logger="erp_api.internal"):
        listener._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener._task
        await asyncio.sleep(0)
    answer = await _health(app)
    assert answer.status_code == 503
    assert "internal listener" in answer.json()["detail"]
    assert "nobody can sign in" in caplog.text


async def test_stopping_the_listener_is_not_reported(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.CRITICAL, logger="erp_api.internal"):
        listener = await start_internal_listener(HOST, 0)
        await listener.stop()
        await asyncio.sleep(0)
    assert caplog.records == []
