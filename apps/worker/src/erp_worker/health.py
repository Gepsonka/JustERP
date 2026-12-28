"""``/health`` and ``/ready`` of the worker, for whoever runs its container (issue #487).

They mean what they mean for the API: ``/health`` answers while the process
works, and ``/ready`` says whether it can do its work now, which takes the
database. A database that is away is no reason to restart the worker.

The first answer of ``/ready`` and each change of it are logged, a "no" with its
reason. A log without either line means that nobody got to ask.

Off unless ``WORKER_HEALTH_PORT`` is set, as the Compose files and the Helm
chart do.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Final

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.database import Database

__all__ = ["HealthSettings", "answering"]

logger = logging.getLogger(__name__)

#: How long a client may take to ask.
_ASKING_SECONDS: Final = 5.0


class HealthSettings(BaseSettings):
    """Health settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(env_prefix="WORKER_")

    health_port: int | None = Field(default=None, ge=0, le=65535)


@contextlib.asynccontextmanager
async def answering(database: Database, port: int | None) -> AsyncIterator[int | None]:
    """Answer on ``port`` while the block runs (``0``: any free one); yields the port."""
    if port is None:
        yield None
        return

    said: bool | None = None

    def is_ready() -> bool:
        nonlocal said
        ready = database.is_reached
        if ready is not said:
            said = ready
            if ready:
                logger.info("/ready answers 200: every loop has the database")
            else:
                logger.warning("/ready answers 503: %s", database.why_not_reached)
        return ready

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, ValueError, asyncio.IncompleteReadError):
            try:
                async with asyncio.timeout(_ASKING_SECONDS):
                    asked = await reader.readline()
                    while (await reader.readline()).strip():
                        pass  # the headers
                    writer.write(_answer_to(asked, is_ready))
                    await writer.drain()
            finally:
                writer.close()

    # Every address of the container: Kubernetes asks from outside.
    server = await asyncio.start_server(answer, "0.0.0.0", port)  # noqa: S104
    async with server:
        bound = int(server.sockets[0].getsockname()[1])
        logger.info("answering /health and /ready on port %d", bound)
        yield bound
        server.close()


def _answer_to(asked: bytes, is_ready: Callable[[], bool]) -> bytes:
    words = asked.split()
    path = words[1].partition(b"?")[0] if len(words) > 1 else b""
    if path == b"/health":
        status, body = HTTPStatus.OK, {"status": "ok"}
    elif path == b"/ready":
        ready = is_ready()
        state = "ok" if ready else "unavailable"
        status = HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE
        body = {"status": state, "database": state}
    else:
        status, body = HTTPStatus.NOT_FOUND, {"detail": "Not Found"}
    content = json.dumps(body).encode()
    head = (
        f"HTTP/1.1 {status.value} {status.phrase}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(content)}\r\nConnection: close\r\n\r\n"
    )
    return head.encode() + content
