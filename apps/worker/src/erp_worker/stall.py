"""End a worker whose event loop doesn't answer any more (issue #487).

A handler that computes for minutes without an ``await``, or that keeps calling
a dead connection whatever comes back, stops everything: the other queues, the
renewal of the leases, and the handler's own timeout. Nobody inside the loop can
end that. So a thread watches it, and ends the process when the loop has been
silent for :data:`STALL_SECONDS`; the container starts the worker again.

The message would then do the same to the next worker. So the thread first
counts the attempt as failed, over a connection of its own, and a message with
no attempts left ends as a dead letter.

Some code, such as a regular expression, lets no other thread run either. Then
a timer of the operating system ends the process, a little later and without
counting. It runs only while the process computes, so a worker that was paused,
with its container or its laptop, goes on afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import faulthandler
import logging
import os
import signal
import sys
import threading
import traceback
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

import asyncpg
from erp_core.db import CheckedConnection

__all__ = ["STALL_SECONDS", "InHand", "Watchdog", "running"]

logger = logging.getLogger(__name__)

#: Generous, so that a busy machine is not taken for a stall.
STALL_SECONDS: Final = 300.0
#: The thread looks this often in that time. It counts looks and not seconds,
#: so the time of a pause is not taken for a stall either.
_LOOKS: Final = 20
#: How long counting the attempt may take.
_COUNT_SECONDS: Final = 10.0


@dataclass(frozen=True, slots=True)
class InHand:
    """A handler that runs, and how to count its attempt as failed."""

    name: str
    fail: Callable[[asyncpg.Connection, str], Awaitable[None]]


_in_hand: Final[ContextVar[InHand | None]] = ContextVar("in_hand", default=None)


@contextlib.contextmanager
def running(in_hand: InHand) -> Iterator[None]:
    """Name the handler that the block runs, also in the tasks it starts."""
    token = _in_hand.set(in_hand)
    try:
        yield
    finally:
        _in_hand.reset(token)


class Watchdog:
    """The thread that watches the running event loop."""

    def __init__(self, dsn: str, *, seconds: float = STALL_SECONDS) -> None:
        self._dsn = dsn
        self._seconds = seconds
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._beats = 0
        self._stopped = threading.Event()

    @contextlib.contextmanager
    def watching(self) -> Iterator[None]:
        """Watch the loop while the block runs."""
        if sys.platform != "win32":  # which has no such timer
            # It writes where every thread is, and then the signal ends the process.
            faulthandler.register(signal.SIGVTALRM, all_threads=True, chain=True)
        self._beat()
        self._arm(self._seconds * 1.5)
        context = contextvars.copy_context()  # the component the worker acts as
        thread = threading.Thread(
            target=context.run, args=(self._watch,), name="watchdog", daemon=True
        )
        thread.start()
        try:
            yield
        finally:
            self._stopped.set()
            thread.join()
            self._arm(0)
            if sys.platform != "win32":
                faulthandler.unregister(signal.SIGVTALRM)

    def _beat(self) -> None:
        self._beats += 1
        if not self._stopped.is_set():
            self._loop.call_later(self._seconds / _LOOKS / 2, self._beat)

    def _arm(self, seconds: float) -> None:
        """Send ``SIGVTALRM`` after so much computing, or never for 0.

        The thread arms it again at each look, so it only comes when that gets no turn.
        """
        if sys.platform != "win32":
            signal.setitimer(signal.ITIMER_VIRTUAL, seconds)

    def _watch(self) -> None:
        seen, silent = 0, 0
        while not self._stopped.wait(self._seconds / _LOOKS):
            self._arm(self._seconds * 1.5)
            silent = silent + 1 if self._beats == seen else 0
            seen = self._beats
            if silent >= _LOOKS:
                self._end()

    def _end(self) -> None:
        in_hand = self._culprit()
        logger.critical(
            "the worker has not answered for %gs and ends: %s blocks it, here:\n%s",
            self._seconds,
            in_hand.name if in_hand else "something",
            self._where(),
        )
        if in_hand is not None:
            try:
                asyncio.run(self._count(in_hand))
            except Exception:
                logger.exception("could not count the attempt of %s", in_hand.name)
        logging.shutdown()
        os._exit(1)

    def _culprit(self) -> InHand | None:
        task = asyncio.current_task(self._loop)
        return task.get_context().get(_in_hand) if task is not None else None

    def _where(self) -> str:
        """The lines of code the loop's thread is in; they hold no values."""
        frame = sys._current_frames().get(self._loop_thread)  # noqa: SLF001 -- the documented way
        return "".join(traceback.format_stack(frame, limit=8)) if frame else ""

    async def _count(self, in_hand: InHand) -> None:
        async with asyncio.timeout(_COUNT_SECONDS):
            connection = await asyncpg.connect(self._dsn, connection_class=CheckedConnection)
            try:
                await in_hand.fail(
                    connection, f"blocked the worker for {self._seconds:g}s without an await"
                )
            finally:
                connection.terminate()
