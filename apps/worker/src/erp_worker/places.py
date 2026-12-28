"""Sharing the places of the queues ``long`` and ``webhooks`` (issues #541, #597).

The other queues run one message at a time. On ``long`` a job may take many
minutes, and on ``webhooks`` it waits for somebody else's server. So a worker
runs several at once there, and nobody's work may hold up everybody else's:

- For ``long`` a worker has as many places as it runs child processes
  (``CHILD_PROCESSES``), because the heavy jobs work in one.
- On a queue with both kinds the bulk jobs (``@job(bulk=True)``, and scheduled
  ones) together leave one place free for the jobs a person waits for, and those
  leave one for bulk jobs.
- A job without a transaction (``@job(transaction=False)``) waits for another
  server and needs no place. One of them runs beside the others.

Those three hold in each worker. Which job is next is decided for all workers
together, in the database (:func:`erp_core.queue.claim_in_turn`): one of each
name for a tenant, and a tenant with nothing running of that kind first.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Coroutine, Mapping
from typing import Any, Final, Literal

from erp_core.db import cancel_requested
from erp_core.jobs import JobRegistry, JobSpec
from erp_core.queue import QueueMessage

__all__ = ["Places", "run_in_places"]

logger = logging.getLogger(__name__)

type _Load = Literal["bulk", "quick", "waiting"]

_LOADS: Final[tuple[_Load, ...]] = ("bulk", "quick", "waiting")
#: How long to wait before looking for a new message when there was none.
_PAUSE_SECONDS: Final = 1.0


def _load(spec: JobSpec) -> _Load:
    if not spec.transaction:
        return "waiting"
    return "bulk" if spec.bulk else "quick"


class Places:
    """The places of one worker: how many jobs of which load run."""

    def __init__(self, jobs: JobRegistry, queue: str, number: int) -> None:
        specs = [jobs.get(name)[0] for name in jobs.names]
        self._loads = {spec.name: _load(spec) for spec in specs if spec.queue == queue}
        self._number = number
        # One kind leaves a place to the other, where there is another one.
        both = {"bulk", "quick"} <= set(self._loads.values())
        self._most_of_a_kind = max(1, number - 1) if both else number
        self._running: Counter[_Load] = Counter()

    @property
    def kinds(self) -> Mapping[str, str]:
        """Which jobs take turns with each other: those that share places."""
        return self._loads

    def take(self, handler: str) -> None:
        """Count a job that starts."""
        self._running[self._load_of(handler)] += 1

    def give_back(self, handler: str) -> None:
        """Count a job that ended."""
        self._running[self._load_of(handler)] -= 1

    def are_full(self) -> bool:
        """Whether no job at all may start."""
        return not any(self._has_room(load) for load in _LOADS)

    def without_room(self) -> set[str]:
        """The jobs that may not start now."""
        return {name for name, load in self._loads.items() if not self._has_room(load)}

    def _has_room(self, load: _Load) -> bool:
        if load == "waiting":
            return not self._running[load]
        if self._running["bulk"] + self._running["quick"] >= self._number:
            return False
        return self._running[load] < self._most_of_a_kind

    def _load_of(self, handler: str) -> _Load:
        return self._loads.get(handler, "quick")  # an unknown job is only put away


async def run_in_places(
    places: Places,
    *,
    claim: Callable[[Collection[str]], Awaitable[QueueMessage | None]],
    run: Callable[[QueueMessage], Coroutine[Any, Any, None]],
    stop_event: asyncio.Event,
) -> None:
    """Start jobs as places get free, until ``stop_event`` is set; then wait for the running ones.

    ``claim`` gets the names of the jobs it must pass over. Cancelled, this
    cancels the jobs and waits for them.
    """
    running: dict[asyncio.Task[None], str] = {}
    stopped = asyncio.create_task(_wait_for(stop_event))
    try:
        while not stop_event.is_set():
            message = None if places.are_full() else await _claimed(claim, places.without_room())
            if message is not None:
                handler = _handler_of(message)
                places.take(handler)
                running[asyncio.create_task(run(message))] = handler
            ended, _ = await asyncio.wait(
                {stopped, *running},
                timeout=_PAUSE_SECONDS if message is None else 0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in ended - {stopped}:
                places.give_back(running.pop(task))
                _report(task)
        if running:
            await asyncio.wait(running)
            for task in running:
                _report(task)
    finally:
        stopped.cancel()
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def _wait_for(event: asyncio.Event) -> None:
    await event.wait()


async def _claimed(
    claim: Callable[[Collection[str]], Awaitable[QueueMessage | None]], skip: Collection[str]
) -> QueueMessage | None:
    try:
        return await claim(skip)
    except asyncio.CancelledError:
        if cancel_requested():
            raise
        # Ending here would stop the queue while the worker looks healthy.
        logger.exception("unrequested CancelledError while claiming a job; carrying on")
        return None


def _handler_of(message: QueueMessage) -> str:
    try:
        return str(json.loads(message.message or "")["handler"])
    except (KeyError, TypeError, ValueError):
        return ""  # malformed: running it puts it away


def _report(task: asyncio.Task[None]) -> None:
    """Log how a job's task failed; the message is delivered again when its lease runs out."""
    if task.cancelled():
        logger.error("a job in a place ended with an unrequested CancelledError")
    elif (error := task.exception()) is not None:
        logger.error("runner bug in a place", exc_info=error)
