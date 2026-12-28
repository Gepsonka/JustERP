"""Shared realtime-live-hint primitives (``ARCHITECTURE.md`` §17.3).

The worker dispatcher notifies :data:`REALTIME_CHANNEL` once per entity
event; every API replica holds one ``LISTEN`` subscription on it and fans
hints out to SSE subscribers in memory. This module owns the channel name
(both the worker publisher and the API hub import it) plus the reconnect
supervisor every ``LISTEN`` connection runs under.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any, Final

import asyncpg

from erp_core.data.checked import CheckedConnection

__all__ = [
    "LISTENER_BACKOFF_INITIAL",
    "LISTENER_BACKOFF_MAX",
    "REALTIME_CHANNEL",
    "ListenerNotification",
    "supervise_channel_listener",
]

logger = logging.getLogger(__name__)

#: Postgres channel the worker notifies per entity event (§17.3).
REALTIME_CHANNEL: Final[str] = "realtime_hints"

#: Reconnect backoff for ``LISTEN`` supervisors (seconds).
LISTENER_BACKOFF_INITIAL: Final[float] = 0.5
LISTENER_BACKOFF_MAX: Final[float] = 30.0

#: An asyncpg ``add_listener`` callback (connection, pid, channel, payload).
ListenerNotification = Callable[[Any, int, str, str], Any]


async def supervise_channel_listener(  # noqa: C901, PLR0915 reconnect state machine; backoff and subscribed flags are shared across the branches
    url: str,
    channel: str,
    on_notification: ListenerNotification,
    *,
    application_name: str,
    on_connected: Callable[[], None] | None = None,
    on_disconnected: Callable[[], None] | None = None,
    seed: asyncpg.Connection | None = None,
    is_stopping: Callable[[], bool] | None = None,
) -> None:
    """Hold one ``LISTEN`` subscription; reconnect with backoff until cancelled.

    ``seed`` (when given) is an already-open connection the supervisor
    takes ownership of, so callers that probed reachability keep using it
    instead of connecting twice. ``on_connected`` runs after every
    successful (re)subscribe — use it for work that must repeat because
    notifications may have been missed during an outage (e.g. evicting a
    cache). ``on_disconnected`` runs when an established subscription is
    lost and a reconnect follows (not on the initial connect failures
    and not on shutdown). Cancellation closes the connection and returns
    silently; the lifespan owns the task.
    """
    stopping = is_stopping if is_stopping is not None else (lambda: False)
    connection = seed
    backoff = LISTENER_BACKOFF_INITIAL
    subscribed = False
    is_away = False
    try:
        while not stopping():
            if connection is None:
                try:
                    connection = await asyncpg.connect(
                        url,
                        timeout=5,
                        server_settings={"application_name": application_name},
                        connection_class=CheckedConnection,
                    )
                except Exception:
                    # Said once, however long it takes.
                    logger.log(
                        logging.DEBUG if is_away else logging.WARNING,
                        "%s listener: connect failed; trying again until it works",
                        channel,
                        exc_info=True,
                    )
                    is_away = True
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, LISTENER_BACKOFF_MAX)
                    continue
            loop = asyncio.get_running_loop()
            terminated = loop.create_future()

            def _on_terminate(
                _conn: object,
                _loop: asyncio.AbstractEventLoop = loop,
                _terminated: asyncio.Future[bool] = terminated,
            ) -> None:
                if not _terminated.done():
                    _loop.call_soon_threadsafe(_terminated.set_result, True)  # noqa: FBT003 Future.set_result takes the value positionally

            try:
                connection.add_termination_listener(_on_terminate)
                await connection.add_listener(channel, on_notification)
            except Exception:
                if subscribed and on_disconnected is not None:
                    on_disconnected()
                subscribed = False
                logger.warning(
                    "%s listener: subscribe failed; reconnecting",
                    channel,
                    exc_info=True,
                )
                with contextlib.suppress(Exception):
                    await connection.close()
                connection = None
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, LISTENER_BACKOFF_MAX)
                continue
            backoff = LISTENER_BACKOFF_INITIAL
            subscribed = True
            is_away = False
            if on_connected is not None:
                on_connected()
            await terminated
            subscribed = False
            if on_disconnected is not None and not stopping():
                on_disconnected()
            with contextlib.suppress(Exception):
                await connection.close()
            connection = None
    finally:
        if connection is not None:
            with contextlib.suppress(Exception):
                await connection.close()
