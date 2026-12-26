"""After-commit publishes: what replaces the ``NOTIFY`` triggers (issue #361).

Postgres no longer notifies anyone by itself: the ``events.outbox`` and
``meta.*`` triggers are gone. The code that writes those tables publishes
instead, through :func:`publish`, and the message goes out only once the
writing transaction has committed, never for rolled-back work:

- inside :func:`publishing_transaction` (or a :class:`PublishScope` the
  engine transactions open), :func:`publish` only records the message; when
  the transaction commits the scope sends what it recorded, **one message
  per channel** (:func:`register_coalescer` merges several payloads of a
  channel into one), and a rollback drops it. A scope nested in another
  scope hands its messages to the outer one when it succeeds, and drops
  them when it rolls back, so a rolled-back savepoint publishes nothing;
- outside a scope, on a connection with no open transaction (an autocommit
  statement that already committed), it sends at once;
- outside a scope, inside a transaction some other code opened with a
  plain ``connection.transaction()``, it sends within that transaction, and
  Postgres holds the message back until the transaction commits (and drops
  it on a rollback). This keeps every write path correct; the kernel's own
  transactions (requests, jobs, module lifecycle, metadata sync, the CLI and
  platform routes) all open a scope, so they publish after commit.

A savepoint the write layer takes for a hooked write is not a scope: when a
later hook of the same write raises, a message an earlier hook published
stays recorded. That errs on the safe side (one extra cache eviction or
dispatcher wake-up), and it only happens when the caller catches the error
and commits anyway.

The transport is still ``pg_notify``, so the listeners (the compiled-metadata
cache, the outbox dispatcher) are unchanged; issue #363 replaces it behind
this API. The in-memory double (:class:`~erp_core.testing.InMemoryTables`)
has no transport: publishing on it does nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final

import asyncpg

from erp_core.data.connection import TenantConnection

__all__ = [
    "Publication",
    "PublishScope",
    "commit_and_publish",
    "finish_despite_cancellation",
    "publish",
    "publishing_transaction",
    "register_coalescer",
]

logger = logging.getLogger(__name__)

#: Merges the payloads one transaction published on a channel into one.
type Coalescer = Callable[[Sequence[str]], str]

#: A message waiting for its transaction: ``(channel, payload)``.
type Publication = tuple[str, str]

_coalescers: dict[str, Coalescer] = {}

#: The open scopes per raw connection, innermost last.
_scopes: Final[weakref.WeakKeyDictionary[Any, list[PublishScope]]] = weakref.WeakKeyDictionary()

_SEND_SQL: Final = "SELECT pg_notify(c, p) FROM unnest($1::text[], $2::text[]) AS n(c, p)"


def register_coalescer(channel: str, coalescer: Coalescer) -> None:
    """Merge several payloads published on ``channel`` in one transaction.

    The coalescer gets the distinct payloads in publishing order and returns
    the one payload to send; it must cover every one of them (the listener
    must react at least as broadly to the result). Without a coalescer,
    distinct payloads of a channel are sent one by one.
    """
    _coalescers[channel] = coalescer


def _raw(connection: Any) -> Any:
    """The asyncpg connection behind ``connection`` (unwrapping the tenant and pool wrappers)."""
    if isinstance(connection, TenantConnection):
        connection = connection.unscoped
    if isinstance(connection, asyncpg.pool.PoolConnectionProxy):
        connection = connection._con  # noqa: SLF001 - the proxy's own connection, stable per acquire
    return connection


def _has_transport(raw: Any) -> bool:
    return isinstance(raw, asyncpg.Connection)


class PublishScope:
    """The messages one transaction (or savepoint) published, sent after it commits.

    :func:`publishing_transaction` is the usual way in. Code that drives the
    transaction by hand (``start`` / ``commit`` / ``rollback``) opens a scope
    with :meth:`open` when it starts the transaction and calls
    :meth:`committed` after the commit or :meth:`rolled_back` after the
    rollback (or a failed commit), exactly once.
    """

    __slots__ = ("_closed", "_messages", "_raw")

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._messages: dict[str, list[str]] = {}
        self._closed = False

    @classmethod
    def open(cls, connection: Any) -> PublishScope:
        """Open a scope on ``connection``: :func:`publish` records into it from now on."""
        raw = _raw(connection)
        scope = cls(raw)
        if _has_transport(raw):
            _scopes.setdefault(raw, []).append(scope)
        return scope

    def record(self, channel: str, payload: str) -> None:
        """Remember one message (a payload already recorded on the channel is kept once)."""
        payloads = self._messages.setdefault(channel, [])
        if payload not in payloads:
            payloads.append(payload)

    def pending(self) -> list[Publication]:
        """What :meth:`committed` would send: one message per coalesced channel."""
        out: list[Publication] = []
        for channel, payloads in self._messages.items():
            coalescer = _coalescers.get(channel)
            if coalescer is not None and len(payloads) > 1:
                out.append((channel, coalescer(payloads)))
            else:
                out.extend((channel, payload) for payload in payloads)
        return out

    def _close(self) -> PublishScope | None:
        """Leave the connection's scope stack; returns the enclosing scope, if any."""
        if self._closed:
            raise RuntimeError("this publish scope is already closed")
        self._closed = True
        stack = _scopes.get(self._raw)
        if not stack:
            return None
        if self in stack:
            stack.remove(self)
        if not stack:
            del _scopes[self._raw]
            return None
        return stack[-1]

    def rolled_back(self) -> None:
        """The transaction rolled back: drop every recorded message."""
        self._close()
        self._messages.clear()

    async def committed(self) -> None:
        """The transaction (or savepoint) committed: send, or hand over to the outer scope.

        After a real commit it never raises: a failed send is logged (the
        listeners recover: the dispatcher also polls, the metadata cache is
        versioned and reloads on reconnect). Nested in a plain transaction
        (the messages are sent inside it) a failed send raises, like any
        failed statement.

        Cancellation does not interrupt the send: the task waits until the
        statement has finished, so the connection is idle again before the
        caller releases it or rolls back, and then raises
        :class:`asyncio.CancelledError`. A send that failed meanwhile is
        logged, since the cancellation is what propagates.
        """
        outer = self._close()
        if outer is not None:
            for channel, payloads in self._messages.items():
                for payload in payloads:
                    outer.record(channel, payload)
            return
        await finish_despite_cancellation(
            _send(self._raw, self.pending()), description="publishing"
        )


async def finish_despite_cancellation(work: Coroutine[Any, Any, None], *, description: str) -> None:
    """Run ``work`` to its end even when the calling task is cancelled.

    For statements whose outcome must be known, and whose connection must be
    idle again, before the caller goes on (a repeated cancellation waits on
    as well). The cancellation is raised once ``work`` has finished; a
    failure of ``work`` meanwhile is logged as ``description``, since the
    cancellation is what propagates.
    """
    task = asyncio.ensure_future(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        failure = None if task.cancelled() else task.exception()
        if failure is not None:
            logger.error(  # noqa: TRY400 - the failure is the task's, not the current one
                "%s failed while the caller was cancelled", description, exc_info=failure
            )
        raise


async def _send(raw: Any, messages: Sequence[Publication]) -> None:
    """Send ``messages`` in one statement (inside a transaction: at its commit).

    A failure after the commit is logged: there is nothing left to undo. A
    failure inside a live transaction raises, so the caller sees its
    transaction is aborted instead of a COMMIT that silently rolls back.
    """
    if not messages or not _has_transport(raw):
        return
    try:
        await raw.execute(
            _SEND_SQL, [channel for channel, _ in messages], [payload for _, payload in messages]
        )
    except Exception:
        if raw.is_in_transaction():
            raise
        logger.exception("publishing %d message(s) failed", len(messages))


async def publish(connection: Any, channel: str, payload: str = "") -> None:
    """Publish ``payload`` on ``channel`` once the current transaction commits.

    See the module docs for the three cases (in a scope, autocommit, in a
    foreign transaction). Called by the write hooks on the published tables
    and by code that changes what a listener caches.
    """
    raw = _raw(connection)
    if not _has_transport(raw):
        return
    stack = _scopes.get(raw)
    if stack:
        stack[-1].record(channel, payload)
        return
    # No scope: autocommit (already committed) or a transaction opened
    # elsewhere, which Postgres holds the message for until it commits.
    await _send(raw, [(channel, payload)])


@asynccontextmanager
async def publishing_transaction(connection: Any, **options: Any) -> AsyncIterator[Any]:
    """``connection.transaction(**options)`` whose publishes go out after it commits.

    A drop-in for ``async with connection.transaction():`` (``connection``
    may be a :class:`TenantConnection`, whose transaction keeps its
    rollback behaviour). Nested in another publishing transaction it is a
    savepoint whose messages join the outer transaction's; nested in a
    plain transaction it sends within that transaction when it succeeds,
    so they still go out only with its commit. A cancellation during the
    commit takes effect after it.
    """
    scope = PublishScope.open(connection)
    transaction = connection.transaction(**options)
    try:
        entered = await transaction.__aenter__()
        try:
            yield entered
        except BaseException as exc:
            await transaction.__aexit__(type(exc), exc, exc.__traceback__)
            raise
    except BaseException:
        scope.rolled_back()
        raise
    await commit_and_publish(lambda: transaction.__aexit__(None, None, None), scope)


async def commit_and_publish(commit: Callable[[], Awaitable[object]], scope: PublishScope) -> None:
    """Commit, then send what the transaction published.

    Runs to its end even when the task is cancelled: interrupting a
    ``COMMIT`` leaves its outcome unknown, and a commit that went through
    must still publish. Raises only when the commit itself failed.
    """

    async def _commit_and_publish() -> None:
        try:
            await commit()
        except BaseException:
            scope.rolled_back()
            raise
        await scope.committed()

    await finish_despite_cancellation(_commit_and_publish(), description="commit")
