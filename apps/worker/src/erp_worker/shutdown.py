"""Graceful shutdown of the worker on SIGTERM and SIGINT (issue #396).

The first signal sets the one stop event every loop watches: no new queue
claims, schedule ticks or outbox batches. Work in hand has
``WORKER_SHUTDOWN_GRACE_SECONDS`` to finish. What still runs then is
cancelled, so its transaction rolls back and the message returns to the queue
when its lease runs out. A second signal cancels at once.

Some work cannot be cancelled: a thread started with ``asyncio.to_thread``, or
a handler that swallows the cancellation. :data:`CLEANUP_SECONDS` after the
grace period, or after the work in hand when that ends sooner, the process ends
regardless, which drops its connections (and so rolls back) before the
orchestrator has to send SIGKILL. Only a :class:`Shutdown` told that it owns the
process (``force_exit``) does that: :func:`erp_worker.main.main` creates it so.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import signal
import threading
import time
from collections.abc import Collection, Coroutine
from typing import Any, Final

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["CLEANUP_SECONDS", "Shutdown", "ShutdownSettings", "first_of"]

logger = logging.getLogger(__name__)

#: Time for rollbacks and pool closes after the grace period. With the default
#: grace period the process is gone within Docker's 10 s stop timeout.
CLEANUP_SECONDS: Final = 3.0


class ShutdownSettings(BaseSettings):
    """Shutdown settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(env_prefix="WORKER_")

    shutdown_grace_seconds: float = Field(default=5.0, ge=0, le=3600)


async def first_of(*waits: Coroutine[Any, Any, object], seconds: float | None = None) -> None:
    """Return when one of ``waits`` ends or ``seconds`` pass; cancel the rest."""
    tasks = [asyncio.create_task(wait) for wait in waits]
    try:
        await asyncio.wait(tasks, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()


class Shutdown:
    """The worker's stop event, its signal handlers and the grace period."""

    def __init__(self, grace_seconds: float, *, force_exit: bool = False) -> None:
        self.stop = asyncio.Event()
        self._force = asyncio.Event()
        self._grace_seconds = grace_seconds
        self._force_exit = force_exit
        self._exit_code = 0
        self._exit_timer: threading.Timer | None = None
        self._exit_at = math.inf

    @property
    def owns_process(self) -> bool:
        """Whether the process may be ended by force."""
        return self._force_exit

    def install_signal_handlers(self) -> None:
        """Route SIGTERM and SIGINT of the running loop here."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Windows loops have no signal handlers.
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._on_signal, sig)

    def watch(self, task: asyncio.Task[None]) -> None:
        """Report ``task`` as soon as it fails, without waiting for its group.

        A handler that ignores the group's cancellation would otherwise keep the
        traceback and the exit code from ever surfacing: the process exits with
        a failure :data:`CLEANUP_SECONDS` after the crash at the latest.
        """
        task.add_done_callback(self._on_task_done)

    async def drain(
        self, loops: Collection[asyncio.Task[None]], *, listener: asyncio.Task[None]
    ) -> None:
        """Wait for the loops; once stopping, cancel those still busy at the bound.

        ``listener`` has no work in hand, so it is cancelled as soon as the
        worker stops. Every task is watched for a crash (:meth:`watch`).
        """
        for task in (listener, *loops):
            self.watch(task)
        await first_of(asyncio.wait(loops), self.stop.wait())
        listener.cancel()
        if self.stop.is_set():
            await first_of(asyncio.wait(loops), self._force.wait(), seconds=self._grace_seconds)
            busy = [task for task in loops if not task.done()]
            if busy:
                logger.warning(
                    "shutdown grace period over; cancelling %s",
                    ", ".join(task.get_name() for task in busy),
                )
                for task in busy:
                    task.cancel()
            # What is left are threads and handlers abandoned at their timeout.
            self._exit_within(CLEANUP_SECONDS)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is None:
            return
        logger.error("%s crashed", task.get_name(), exc_info=error)
        self._exit_code = 1
        self._exit_within(CLEANUP_SECONDS)

    def _on_signal(self, sig: signal.Signals) -> None:
        if self.stop.is_set():
            logger.warning("%s again: cancelling the work in hand", sig.name)
            self._force.set()
            self._exit_within(CLEANUP_SECONDS)
            return
        logger.info(
            "%s received: stopping; work in hand has %gs to finish", sig.name, self._grace_seconds
        )
        self.stop.set()
        self._exit_within(self._grace_seconds + CLEANUP_SECONDS)

    def _exit_within(self, seconds: float) -> None:
        """End the process in ``seconds`` if it is still alive; never postpones.

        Does nothing without ``force_exit``.
        """
        exit_at = time.monotonic() + seconds
        if not self._force_exit or exit_at >= self._exit_at:
            return
        if self._exit_timer is not None:
            self._exit_timer.cancel()
        self._exit_at = exit_at
        # A thread, not a loop callback: it must also fire while asyncio.run
        # waits for executor threads after the loops have ended.
        self._exit_timer = threading.Timer(seconds, self._exit_now)
        self._exit_timer.daemon = True
        self._exit_timer.start()

    def _exit_now(self) -> None:
        logger.error(
            "shutdown did not finish in time (a thread or a handler ignores cancellation); exiting"
        )
        os._exit(self._exit_code)
