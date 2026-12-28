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
_CANCEL_REQUEST: Final = 80877102
_READ_ONLY: Final = b"default_transaction_read_only\0on\0"


class DatabaseProxy:
    """Passes connections on to the database, until told otherwise."""

    def __init__(self, dsn: str) -> None:
        parts = urlsplit(dsn)
        self._target = (parts.hostname or "127.0.0.1", parts.port or 5432)
        self._parts = parts
        self._server: asyncio.Server | None = None
        self._port = 0
        self._state: Literal["open", "refusing", "read-only", "silent"] = "open"
        self._refusal = b""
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
        if self._state == "read-only":
            self.cut()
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
        self.refuse("53300", "sorry, too many clients already")

    def refuse(self, code: str, message: str) -> None:
        """End all connections and refuse new ones with this error of Postgres."""
        self._state = "refusing"
        self._refusal = f"SFATAL\0VFATAL\0C{code}\0M{message}\0\0".encode()
        self.cut()

    def only_read(self) -> None:
        """End all connections; new ones cannot write, as after a failover."""
        self._state = "read-only"
        self.cut()

    def fall_silent(self) -> None:
        """Pass nothing on any more, and tell nobody."""
        self._state = "silent"
        self._heard.clear()

    async def _pass_on(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.asked += 1
        self._writers.add(writer)
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            if self._state == "refusing":
                await self._refuse(reader, writer)
                return
            server_reader, server_writer = await asyncio.open_connection(*self._target)
            self._writers.add(server_writer)
            if self._state == "read-only":
                await self._start_read_only(reader, writer, server_writer)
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
        await self._greeting(reader, writer)
        writer.write(b"E" + struct.pack("!i", len(self._refusal) + 4) + self._refusal)
        await writer.drain()
        writer.close()

    async def _start_read_only(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        server_writer: asyncio.StreamWriter,
    ) -> None:
        code, greeting = await self._greeting(reader, writer)
        if code != _CANCEL_REQUEST:
            greeting = greeting[:-1] + _READ_ONLY + b"\0"
        server_writer.write(struct.pack("!i", len(greeting) + 4) + greeting)

    async def _greeting(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[int, bytes]:
        """The first message of a client and its code; the client gets no TLS."""
        while True:
            (length,) = struct.unpack("!i", await reader.readexactly(4))
            greeting = await reader.readexactly(length - 4)
            (code,) = struct.unpack("!i", greeting[:4])
            if code != _SSL_REQUEST:
                return code, greeting
            writer.write(b"N")


@contextlib.asynccontextmanager
async def database_proxy(dsn: str) -> AsyncIterator[DatabaseProxy]:
    """A door that is open, and gone after the block."""
    proxy = DatabaseProxy(dsn)
    await proxy.open()
    try:
        yield proxy
    finally:
        await proxy.stop()
