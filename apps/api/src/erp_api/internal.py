"""Engine-internal endpoints for the sign-in service (issue #362).

The BetterAuth sidecar no longer reads the main database, so it asks the
engine for the claims of every access token it mints:
``GET /internal/v1/token-claims/{user_id}`` answers
:func:`erp_core.kernel.claims.token_claims`. For a service account it sends the
hash of the secret instead, to ``POST /internal/v1/service-account-claims``.

Authenticated with the shared ``AUTH_INTERNAL_SECRET`` (bearer, compared in
constant time) and refused outright while it is unset. Server to server
only, on an internal listener of its own, like the sidecar's internal API:
the public app never mounts this router (``/internal/*`` is a 404 there).
The API process serves it on ``ENGINE_INTERNAL_HOST``:``ENGINE_INTERNAL_PORT``
(host default ``127.0.0.1``), bound at startup by
:func:`start_internal_listener`; a port that cannot be bound stops the API
from starting. Deployments never publish or route that port.

The listener lives inside the API process, so the API runs one worker
process per address: scale with replicas, not ``--workers`` (a second
worker could not bind the same port, and the API refuses to start).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import multiprocessing
import os
import socket
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Annotated, Any, Final
from uuid import UUID

import uvicorn
from erp_core import db
from erp_core.data.publish import publishing_transaction
from erp_core.kernel.account_admin import secret_claims
from erp_core.kernel.claims import token_claims
from fastapi import APIRouter, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

__all__ = [
    "INTERNAL_PREFIX",
    "InternalListener",
    "create_internal_app",
    "router",
    "start_internal_listener",
]

logger = logging.getLogger(__name__)

#: Path prefix of the engine-internal endpoints.
INTERNAL_PREFIX: Final = "/internal/v1"

#: How long startup waits for the internal listener to accept connections.
STARTUP_TIMEOUT_SECONDS: Final = 10.0

#: How often startup checks whether the listener is up.
STARTUP_POLL_SECONDS: Final = 0.01

router = APIRouter(prefix=INTERNAL_PREFIX, include_in_schema=False)


def _require_internal_secret(authorization: str | None) -> None:
    """Require ``Bearer <AUTH_INTERNAL_SECRET>`` (constant time; 503 while it is unset)."""
    secret = os.environ.get("AUTH_INTERNAL_SECRET", "")
    if not secret:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail="AUTH_INTERNAL_SECRET is not configured"
        )
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), secret.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="missing or wrong internal secret")


@router.get("/token-claims/{user_id}")
async def read_token_claims(
    user_id: UUID, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    """The claims the sign-in service stamps into ``user_id``'s access token."""
    _require_internal_secret(authorization)
    pool = await db.get_pool()
    async with pool.acquire() as connection:
        claims = await token_claims(connection, user_id)
    if claims is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no claims for this user")
    return claims


class ServiceAccountCredentials(BaseModel):
    """What the sign-in service knows of a secret: its SHA-256, never the secret."""

    account_id: UUID
    secret_hash: str = Field(pattern="^[0-9a-f]{64}$")


@router.post("/service-account-claims")
async def read_service_account_claims(
    body: ServiceAccountCredentials, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    """The subject and claims of a service account's token (ADR 0014).

    One 404 for every failure: which part was wrong is nobody's business.
    """
    _require_internal_secret(authorization)
    pool = await db.get_pool()
    async with pool.acquire() as connection, publishing_transaction(connection):
        found = await secret_claims(connection, body.account_id, body.secret_hash)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no such account or secret")
    subject, claims = found
    return {"sub": str(subject), "claims": claims}


def create_internal_app() -> FastAPI:
    """The internal listener's app: the internal router only, no OpenAPI or docs."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.include_router(router)
    return app


class _EmbeddedServer(uvicorn.Server):
    """A uvicorn server run as a task beside the API's own server.

    The outer server owns the process signals; this one stops when the API's
    lifespan ends, so it installs no signal handlers of its own.
    """

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@dataclass(slots=True)
class InternalListener:
    """The running internal listener (stop it with :meth:`stop`)."""

    host: str
    port: int
    _server: _EmbeddedServer
    _task: asyncio.Task[None]

    @property
    def is_running(self) -> bool:
        """Whether it still serves: without it no access token can be made."""
        return not self._task.done()

    async def stop(self) -> None:
        """Stop accepting, finish open requests, close the socket."""
        self._server.should_exit = True
        with suppress(asyncio.CancelledError):
            await self._task


def _report_early_end(task: asyncio.Task[None], server: _EmbeddedServer) -> None:
    """Say so when the listener ends although nobody stopped it; ``/health`` fails from then on."""
    if server.should_exit:
        return
    logger.critical(
        "the engine-internal listener has stopped: nobody can sign in until the API is restarted",
        exc_info=None if task.cancelled() else task.exception(),
    )


def _refuse_multiple_workers() -> None:
    """Fail clearly when uvicorn runs more than one worker process.

    Every worker runs the lifespan, and only one can hold the internal port.
    """
    workers = os.environ.get("WEB_CONCURRENCY", "").strip()
    if multiprocessing.parent_process() is not None and workers.isdigit() and int(workers) > 1:
        raise RuntimeError(
            f"the engine-internal listener needs a single API worker process "
            f"(WEB_CONCURRENCY={workers}); scale the API with replicas instead"
        )


def _bind(host: str, port: int) -> socket.socket:
    """A listening socket on ``host``:``port``; a clear startup error when taken."""
    try:
        family = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][0]
        return socket.create_server((host, port), family=family)
    except OSError as exc:
        raise RuntimeError(
            f"cannot listen on {host}:{port} for the engine-internal API "
            f"(ENGINE_INTERNAL_HOST/ENGINE_INTERNAL_PORT): {exc}. Another process holds "
            f"the port, or the API runs more than one worker process; it needs one "
            f"worker per address (scale with replicas, not --workers)"
        ) from exc


async def start_internal_listener(host: str, port: int) -> InternalListener:
    """Bind ``host``:``port`` and serve :func:`create_internal_app` on it.

    Raises :class:`RuntimeError` when the port cannot be bound or the
    listener does not come up, so the API refuses to start instead of
    running without the endpoint the sign-in service depends on.
    ``port`` 0 binds a free port (tests); the bound one is on the result.
    """
    _refuse_multiple_workers()
    sock = _bind(host, port)
    bound_port = int(sock.getsockname()[1])
    # The uvicorn loggers are shared by the whole process: ``log_config=None``
    # leaves them as the API's own server set them up, and ``access_log=False``
    # would strip the handlers of ``uvicorn.access`` for the public API too.
    config = uvicorn.Config(create_internal_app(), lifespan="off", log_config=None)
    server = _EmbeddedServer(config)
    task = asyncio.create_task(server.serve(sockets=[sock]), name="engine-internal-listener")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STARTUP_TIMEOUT_SECONDS
    while not server.started:
        if task.done() or loop.time() > deadline:
            server.should_exit = True
            sock.close()
            error = task.exception() if task.done() and not task.cancelled() else None
            raise RuntimeError(
                f"the engine-internal listener on {host}:{bound_port} did not start"
            ) from error
        await asyncio.sleep(STARTUP_POLL_SECONDS)
    task.add_done_callback(lambda ended: _report_early_end(ended, server))
    logger.info("engine-internal API listening on %s:%s", host, bound_port)
    return InternalListener(host=host, port=bound_port, _server=server, _task=task)
