"""Record what the engine publishes, for tests (issue #361).

:func:`record_published` opens its own connection, listens on the given
channels and records every message that arrives::

    async with record_published(dsn, "meta_changed") as published:
        ...  # commit something
        await published.wait_for(lambda m: m.payload == expected)
        assert published.count("meta_changed") == 1

Messages arrive only after the publishing transaction commits, so a test
asserts "nothing yet" with :meth:`PublishedMessages.settle` (give the
transport a moment, then look).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import asyncpg

__all__ = ["PublishedMessage", "PublishedMessages", "record_published"]


@dataclass(frozen=True, slots=True)
class PublishedMessage:
    """One received message."""

    channel: str
    payload: str

    def json(self) -> Any:
        """The payload parsed as JSON."""
        return json.loads(self.payload)


class PublishedMessages:
    """Messages received so far, in arrival order."""

    def __init__(self) -> None:
        self.messages: list[PublishedMessage] = []

    def receive(self, _connection: object, _pid: int, channel: str, payload: str) -> None:
        """The listener callback (asyncpg's signature)."""
        self.messages.append(PublishedMessage(channel, payload))

    def on(self, channel: str) -> list[PublishedMessage]:
        """The messages received on ``channel``."""
        return [message for message in self.messages if message.channel == channel]

    def count(self, channel: str) -> int:
        """How many messages arrived on ``channel``."""
        return len(self.on(channel))

    def clear(self) -> None:
        """Forget what arrived so far."""
        self.messages.clear()

    async def settle(self, seconds: float = 0.3) -> list[PublishedMessage]:
        """Wait ``seconds`` for stragglers, then return everything received."""
        await asyncio.sleep(seconds)
        return list(self.messages)

    async def wait_for(
        self, predicate: Callable[[PublishedMessage], bool], *, within: float = 5.0
    ) -> PublishedMessage:
        """The first message matching ``predicate``; ``TimeoutError`` if none arrives in time."""
        deadline = time.monotonic() + within
        while True:
            for message in self.messages:
                if predicate(message):
                    return message
            if time.monotonic() > deadline:
                raise TimeoutError(f"no matching message; received {self.messages!r}")
            await asyncio.sleep(0.02)


@asynccontextmanager
async def record_published(dsn: str, *channels: str) -> AsyncIterator[PublishedMessages]:
    """Listen on ``channels`` on a connection of its own while the block runs."""
    connection = await asyncpg.connect(dsn)
    recorder = PublishedMessages()
    try:
        for channel in channels:
            await connection.add_listener(channel, recorder.receive)
        yield recorder
    finally:
        await connection.close()
