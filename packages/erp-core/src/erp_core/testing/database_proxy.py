"""A door before the test database that a test can shut, so the shared server keeps running."""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncIterator
from typing import Final, Literal
from urllib.parse import urlsplit, urlunsplit

__all__ = ["DatabaseProxy", "database_proxy"]

_SSL_REQUEST: Final = 80877103
_TOO_MANY: Final = (
    b"SFATAL\0VFATAL\0C53300\0Msorry, too many clients already\0Fproc.c\0L0\0RInitProcess\0\0"
)


class DatabaseProxy:
    """Passes connections on to the database, until told otherwise."""

    def __init__(self, dsn: str) -> None:
        parts = urlsplit(dsn)
        self._target = (parts.hostname or "127.0.0.1", parts.port or 5432)
        self._parts = parts
        self._server: asyncio.Server | None = None
        self._port = 0
        self._state: Literal["open", "full", "silent"] = "open"
        self._heard = asyncio.Event()
        self._writers: set[asyncio.StreamWriter] = set()
        #: How many connections were asked for.
        self.asked = 0

    @property
    def dsn(self) -> str:
        """The address of the door."""
        user, _, _ = self._parts.netloc.rpartition("@")
        return urlunsplit(self._parts._replace(netloc=f"{user}@127.0.0.1:{self._port}"))

    async def open(self) -> None:
        """Start the server, or start it again."""
        self._state = "open"
        self._heard.set()
        if self._server is None:
            self._server = await asyncio.start_server(self._pass_on, "127.0.0.1", self._port)
            self._port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Stop the server: all connections end, and new ones are refused."""
        if self._server is not None:
            self._server.close()
            self._server = None
        self.cut()

    def cut(self) -> None:
        """End all connections; new ones work."""
        for writer in list(self._writers):
            writer.transport.abort()

    def fill(self) -> None:
        """End all connections and refuse new ones as Postgres does without room."""
        self._state = "full"
        self.cut()

    def fall_silent(self) -> None:
        """Pass nothing on any more, and tell nobody."""
        self._state = "silent"
        self._heard.clear()

    async def _pass_on(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.asked += 1
        self._writers.add(writer)
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            if self._state == "full":
                await self._refuse(reader, writer)
                return
            server_reader, server_writer = await asyncio.open_connection(*self._target)
            self._writers.add(server_writer)
            await asyncio.gather(
                self._copy(reader, server_writer), self._copy(server_reader, writer)
            )

    async def _copy(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(65_536):
                await self._heard.wait()
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _refuse(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            (length,) = struct.unpack("!i", await reader.readexactly(4))
            (code,) = struct.unpack("!i", (await reader.readexactly(length - 4))[:4])
            if code != _SSL_REQUEST:
                break
            writer.write(b"N")
        writer.write(b"E" + struct.pack("!i", len(_TOO_MANY) + 4) + _TOO_MANY)
        await writer.drain()
        writer.close()


@contextlib.asynccontextmanager
async def database_proxy(dsn: str) -> AsyncIterator[DatabaseProxy]:
    """A door that is open, and gone after the block."""
    proxy = DatabaseProxy(dsn)
    await proxy.open()
    try:
        yield proxy
    finally:
        await proxy.stop()
