"""The job queue over plain tables (``ARCHITECTURE.md`` §13.3, issue #361).

One table pair per queue: ``queue.q_<name>`` holds the messages,
``queue.a_<name>`` the archived ones, and ``queue.queues`` lists the known
queues. Postgres keeps only the tables (epic #364); the operations that
used to be the ``queue.*`` SQL functions live here, with the same
semantics:

- :func:`send` enqueues a message, visible after ``delay_seconds`` (0: at
  once; a negative delay too);
- :func:`enqueue_job` sends a job, the one way to do it (:func:`job_message`
  is what it sends);
- :func:`send_again` puts a failed message back, for the worker alone;
- :func:`read` claims up to ``qty`` visible messages, oldest first, but none of
  a suspended tenant (issue #397: they wait until it is reopened), in one
  statement: ``FOR UPDATE SKIP LOCKED`` (concurrent consumers never get the
  same message), ``read_ct`` incremented, and the visibility pushed ``vt``
  seconds forward, so a message reappears if its consumer dies before
  archiving it. The lease runs on the wall clock (``clock_timestamp()``),
  not the transaction time, so it expires even inside a long transaction;
- :func:`claim_in_turn` claims the one message whose turn it is, for a queue
  that shares its places between the tenants;
- :func:`extend` renews the lease of a claimed message and tells whether the
  claim still holds;
- :func:`holds` tells whether a message is still there;
- :func:`release` gives claimed messages up before their lease runs out,
  unless somebody else has claimed them since;
- :func:`archive` moves a message to the archive table, :func:`delete`
  drops it, :func:`pop` reads and drops the oldest visible one (ops
  tooling: no lease, no ``read_ct`` bump);
- :func:`create_queue` registers a queue and creates its tables (DDL: the
  table owner only).

Every operation checks the name first (:func:`valid_queue_name`) and refuses
an unknown queue with :class:`QueueError` instead of a missing-relation
error. Grants still decide who may do what: the worker reads, archives and
deletes; the engine only sends, to the queues its modules granted it.

Statements the typed write API cannot express (the wall-clock visibility,
the claim, the archive move, the column-scoped ``RETURNING msg_id`` the
engine's grant allows) go through :func:`~erp_core.data.raw_write`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import Any, Final
from uuid import UUID

import asyncpg
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from erp_core.data.components import Component, check_queue_operation, current_component
from erp_core.data.connection import TenantConnection
from erp_core.data.writes import Table, raw_write, upsert
from erp_core.data.writes import delete as delete_row
from erp_core.kernel.schema.queue import queue_tables
from erp_core.kernel.schema.writes import kernel_table, write_table

__all__ = [
    "MAX_QUEUE_NAME_LENGTH",
    "WHILE_SUSPENDED",
    "QueueError",
    "QueueMessage",
    "archive",
    "claim_in_turn",
    "create_queue",
    "delete",
    "enqueue_job",
    "extend",
    "job_message",
    "names",
    "neglected",
    "pop",
    "read",
    "release",
    "send",
    "send_again",
    "valid_queue_name",
]

#: Longest queue name: ``q_``/``a_`` plus the name stays under Postgres's
#: 63-byte identifier cap (the ``queue.queues`` CHECK holds the same rule).
MAX_QUEUE_NAME_LENGTH: Final = 47

_NAME: Final = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

#: Marks a message, set to ``true``, that is read although its tenant is suspended.
WHILE_SUSPENDED: Final = "while_suspended"

#: A condition for a message ``c`` that may be worked on now. ``NOT IN`` and not
#: ``NOT EXISTS``: Postgres then asks for the few suspended tenants once and
#: still walks the messages in order.
_NOT_SUSPENDED_SQL: Final = (
    f"(c.message->>'{WHILE_SUSPENDED}' = 'true' OR COALESCE(c.message->>'tenant_id', '')"  # noqa: S608 constants
    " NOT IN (SELECT t.id::text FROM core.tenant t WHERE t.status = 'suspended'))"
)

#: The registry of known queues.
QUEUES: Final = kernel_table("queue.queues")
#: Which tenant had a place when (:func:`claim_in_turn`).
TURNS: Final = kernel_table("queue.turns")

#: How long Postgres waits for the next statement of a claim before it gives up
#: on the worker, which would otherwise hold the queue's lock for hours.
_CLAIM_IDLE_MILLISECONDS: Final = 5_000

_DIALECT: Final = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]


class QueueError(ValueError):
    """An invalid or unknown queue name, or an invalid read argument."""


@dataclass(frozen=True, slots=True)
class QueueMessage:
    """A message as :func:`read` or :func:`pop` returns it (``message`` is JSON text)."""

    msg_id: int
    read_ct: int
    enqueued_at: datetime
    vt: datetime
    message: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> QueueMessage:
        """Build one from a returned queue row."""
        return cls(
            msg_id=int(row["msg_id"]),
            read_ct=int(row["read_ct"]),
            enqueued_at=row["enqueued_at"],
            vt=row["vt"],
            message=row["message"],
        )


def valid_queue_name(name: object) -> bool:
    """Whether ``name`` is a well-formed queue name (letters, digits, ``_``; at most 47)."""
    return (
        isinstance(name, str)
        and len(name) <= MAX_QUEUE_NAME_LENGTH
        and _NAME.fullmatch(name) is not None
    )


def _checked(name: str) -> str:
    if not valid_queue_name(name):
        raise QueueError(f"invalid queue name: {name!r}")
    return name


@cache
def _tables(name: str) -> tuple[Table, Table]:
    """The message and archive tables of the (well-formed) queue ``name``."""
    messages, archived = queue_tables(name)
    return write_table(messages), write_table(archived)


@contextmanager
def _known(name: str) -> Iterator[None]:
    """Report a queue whose tables do not exist as unknown."""
    try:
        yield
    except asyncpg.UndefinedTableError as exc:
        raise QueueError(f"unknown queue: {name!r}") from exc


def _allowed(connection: Any, operation: str) -> None:
    """Refuse ``operation`` to the acting component (issue #362).

    A tenant connection acts as the engine unless the code declared another
    component; on a plain connection only a declared component is checked.
    """
    component = current_component()
    if component is None and isinstance(connection, TenantConnection):
        component = Component.ENGINE
    check_queue_operation(operation, component)


def _json_text(message: Mapping[str, Any] | str) -> str:
    return message if isinstance(message, str) else json.dumps(dict(message))


async def create_queue(connection: Any, name: str) -> None:
    """Register ``name`` and create its tables, creating only what is missing.

    Re-running never touches existing tables or their messages; a missing
    table pair for a registered name is recreated. DDL: only the table
    owner (migrations, the CLI, tests) can call it.
    """
    _allowed(connection, "create")
    _checked(name)
    await upsert(connection, QUEUES, {"name": name}, conflict=["name"], update=None)
    for table in queue_tables(name):
        create = CreateTable(table, if_not_exists=True)
        await connection.execute(str(create.compile(dialect=_DIALECT)))


#: What a job message may say about the call: ``fn(ctx, *args, **kwargs)``.
_CALL_KEYS: Final = frozenset({"args", "kwargs"})


def job_message(
    handler: str,
    tenant_id: UUID,
    *,
    args: Sequence[Any] = (),
    kwargs: Mapping[str, Any] | None = None,
    event_id: UUID | None = None,
    while_suspended: bool = False,
) -> dict[str, Any]:
    """The message that has the worker call the job ``handler``: ``fn(ctx, *args, **kwargs)``."""
    # The worker would drop a job of no tenant, and call one with a text letter by letter.
    try:
        UUID(str(tenant_id))
    except ValueError:
        raise QueueError(f"job {handler!r} needs a tenant, not {tenant_id!r}") from None
    if isinstance(args, (str, bytes)):
        raise QueueError(f"job {handler!r} takes a list of arguments, not a text")
    call: dict[str, Any] = {}
    if args:
        call["args"] = list(args)
    if kwargs:
        call["kwargs"] = dict(kwargs)
    message: dict[str, Any] = {
        "handler": str(handler),
        "tenant_id": str(tenant_id),
        "payload": call,
        "attempts": 0,
    }
    if event_id is not None:
        message["event_id"] = str(event_id)
    if while_suspended:
        message[WHILE_SUSPENDED] = True
    return message


async def enqueue_job(
    connection: Any,
    *,
    queue: str,
    handler: str,
    tenant_id: UUID,
    args: Sequence[Any] = (),
    kwargs: Mapping[str, Any] | None = None,
    event_id: UUID | None = None,
    delay_seconds: float = 0,
    while_suspended: bool = False,
) -> int:
    """Enqueue a ``@job`` call on ``queue`` in the caller's transaction; returns its id.

    The one way to send a job, for the kernel, the worker and the modules.
    ``event_id`` has it delivered once when the caller has a natural key for it.
    ``while_suspended`` runs it although the tenant is suspended.
    """
    message = job_message(
        handler,
        tenant_id,
        args=args,
        kwargs=kwargs,
        event_id=event_id,
        while_suspended=while_suspended,
    )
    return await send(connection, queue, message, delay_seconds=delay_seconds)


def _check_job_message(message: Mapping[str, Any] | str) -> None:
    """Refuse a new job message that the worker would call wrong (issue #598).

    A job message names its ``handler``. Only the worker sends one that has
    been tried (``attempts``), with :func:`send_again`.
    """
    if isinstance(message, str):
        try:
            message = json.loads(message)
        except ValueError:
            return  # the table refuses it
    if not isinstance(message, Mapping) or "handler" not in message:
        return
    call = message.get("payload", {})
    if message.get("attempts") or not (
        isinstance(call, Mapping)
        and _CALL_KEYS.issuperset(call)
        and isinstance(call.get("args", []), list)
        and isinstance(call.get("kwargs", {}), Mapping)
    ):
        raise QueueError(f"job message for {message['handler']!r}: send it with enqueue_job()")


async def send(
    connection: Any,
    queue: str,
    message: Mapping[str, Any] | str,
    *,
    delay_seconds: float = 0,
) -> int:
    """Enqueue ``message`` (a mapping or JSON text) on ``queue``; returns its id.

    Visible after ``delay_seconds`` on the database clock (0 or less: at
    once). Runs in the caller's transaction: the message exists only if it
    commits.
    """
    _check_job_message(message)
    return await _insert(connection, queue, message, delay_seconds)


async def send_again(
    connection: Any,
    queue: str,
    message: Mapping[str, Any] | str,
    *,
    delay_seconds: float = 0,
) -> int:
    """:func:`send` for a message that failed, which goes back as it is.

    The worker's retry: refusing what it claimed would keep it on the queue for
    ever.
    """
    return await _insert(connection, queue, message, delay_seconds)


async def _insert(
    connection: Any, queue: str, message: Mapping[str, Any] | str, delay_seconds: float
) -> int:
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            f"INSERT INTO {messages.qualified} (vt, message)"  # noqa: S608 quoted name of a checked queue
            " VALUES (clock_timestamp() + make_interval(secs => $1::double precision), $2::jsonb)"
            " RETURNING msg_id",
            float(delay_seconds or 0),
            _json_text(message),
            op="insert",
        )
    return int(rows[0]["msg_id"])


async def read(connection: Any, queue: str, *, vt: int, qty: int) -> list[QueueMessage]:
    """Claim up to ``qty`` visible messages of ``queue`` for ``vt`` seconds, oldest first.

    One statement. Claimed rows are locked ``FOR UPDATE SKIP LOCKED`` while
    the statement runs, so concurrent readers never get the same message;
    each gets ``read_ct + 1`` and becomes invisible until ``vt`` seconds
    from now (wall clock). Returns the claimed messages with their new
    ``read_ct`` and ``vt``. The messages of a suspended tenant stay where they
    are and hold up nobody else's.
    """
    _allowed(connection, "read")
    messages, _ = _tables(_checked(queue))
    if qty < 1:
        raise QueueError(f"qty must be positive, got {qty}")
    if vt < 0:
        raise QueueError(f"visibility timeout must not be negative, got {vt}")
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            "WITH claimed AS ("  # noqa: S608 quoted name of a checked queue
            f" SELECT c.msg_id FROM {messages.qualified} AS c"
            f" WHERE c.vt <= clock_timestamp() AND {_NOT_SUSPENDED_SQL}"
            " ORDER BY c.msg_id LIMIT $1 FOR UPDATE SKIP LOCKED)"
            f" UPDATE {messages.qualified} AS q"
            " SET vt = clock_timestamp() + make_interval(secs => $2::double precision),"
            " read_ct = q.read_ct + 1"
            " FROM claimed WHERE q.msg_id = claimed.msg_id"
            " RETURNING q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message",
            qty,
            float(vt),
            op="update",
        )
    return sorted((QueueMessage.from_row(row) for row in rows), key=lambda m: m.msg_id)


async def names(connection: Any) -> list[str]:
    """The registered queues."""
    _allowed(connection, "read")
    rows = await connection.fetch("SELECT name FROM queue.queues ORDER BY name")
    return [str(row["name"]) for row in rows]


async def neglected(connection: Any, queue: str, *, seconds: float) -> int:
    """How many messages of ``queue`` have waited for ``seconds`` while no worker took any."""
    _allowed(connection, "read")
    messages, archived = _tables(_checked(queue))
    with _known(queue):
        number = await connection.fetchval(
            f"SELECT count(*) FROM {messages.qualified}"  # noqa: S608 quoted names of a checked queue
            " WHERE vt <= clock_timestamp() - make_interval(secs => $1::double precision)"
            f" AND NOT EXISTS (SELECT 1 FROM {messages.qualified}"
            " WHERE read_ct > 0 AND vt > clock_timestamp())"
            f" AND NOT EXISTS (SELECT 1 FROM {archived.qualified}"
            " WHERE archived_at > clock_timestamp() - make_interval(secs => $1::double precision))",
            float(seconds),
        )
    return int(number)


async def claim_in_turn(
    connection: Any,
    queue: str,
    *,
    vt: int,
    skip: Collection[str] = (),
    kinds: Mapping[str, str] | None = None,
) -> QueueMessage | None:
    """Claim the one job of ``queue`` whose turn it is, for ``vt`` seconds.

    For a queue that runs several jobs at once. A job is passed over while

    - its handler is in ``skip``, because the caller has no place for it;
    - another job of the same tenant and handler is running, in any process;
    - its tenant is suspended, as with :func:`read`.

    Among the others a tenant with nothing running of the same kind comes first,
    then the one whose last turn is longest ago, then the oldest message.
    ``kinds`` names the kind of each handler; those it leaves out are of one kind.

    All of that is in the tables, so it holds between workers and after a crash.
    A message is running while its lease lasts, so claim only what starts at
    once. Workers claim one after the other, by locking the queue's row; without
    that, two could start jobs of one tenant in the same moment.
    """
    _allowed(connection, "read")
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        async with connection.transaction():
            # A worker cut off from the network keeps no other one from claiming.
            await connection.execute(
                f"SET LOCAL idle_in_transaction_session_timeout = {_CLAIM_IDLE_MILLISECONDS}"
            )
            # With thousands waiting Postgres would compile the query, for longer than it runs.
            await connection.execute("SET LOCAL jit = off")
            await connection.execute(
                "SELECT 1 FROM queue.queues WHERE name = $1 FOR NO KEY UPDATE", queue
            )
            rows = await raw_write(
                connection,
                messages,
                "WITH running AS ("  # noqa: S608 quoted name of a checked queue
                " SELECT message->>'tenant_id' AS tenant, message->>'handler' AS handler"
                f" FROM {messages.qualified} WHERE read_ct > 0 AND vt > clock_timestamp()),"
                " waiting AS ("
                " SELECT msg_id, message->>'tenant_id' AS tenant, message->>'handler' AS handler"
                f" FROM {messages.qualified} AS c"
                f" WHERE c.vt <= clock_timestamp() AND {_NOT_SUSPENDED_SQL}),"
                " claimed AS ("
                " SELECT w.msg_id FROM waiting AS w"
                " LEFT JOIN queue.turns AS t ON t.queue = $1 AND t.tenant_id::text = w.tenant"
                " WHERE coalesce(w.handler, '') <> ALL($2::text[])"
                " AND NOT EXISTS (SELECT 1 FROM running AS r"
                " WHERE r.tenant = w.tenant AND r.handler = w.handler)"
                " ORDER BY EXISTS (SELECT 1 FROM running AS r WHERE r.tenant = w.tenant"
                " AND $4::jsonb ->> r.handler IS NOT DISTINCT FROM $4::jsonb ->> w.handler),"
                " t.started_at NULLS FIRST, w.msg_id LIMIT 1)"
                f" UPDATE {messages.qualified} AS q"
                " SET vt = clock_timestamp() + make_interval(secs => $3::double precision),"
                " read_ct = q.read_ct + 1"
                " FROM claimed WHERE q.msg_id = claimed.msg_id AND q.vt <= clock_timestamp()"
                " RETURNING q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message",
                queue,
                list(skip),
                float(vt),
                json.dumps(dict(kinds or {})),
                op="update",
            )
            if not rows:
                return None
            message = QueueMessage.from_row(rows[0])
            tenant_id = _tenant_of(message)
            if tenant_id is not None:
                await upsert(
                    connection,
                    TURNS,
                    {"queue": queue, "started_at": message.vt - timedelta(seconds=vt)},
                    conflict=["queue"],
                    update=["started_at"],
                    tenant_id=tenant_id,
                )
            return message


def _tenant_of(message: QueueMessage) -> UUID | None:
    try:
        return UUID(json.loads(message.message or "")["tenant_id"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None  # malformed: the consumer archives it


async def extend(connection: Any, queue: str, message: QueueMessage, *, vt: int) -> bool:
    """Keep ``message``, as :func:`read` returned it, for ``vt`` more seconds from now.

    ``False`` when the claim no longer holds: the lease ran out and somebody
    else claimed the message (see :func:`release` for how a claim is told), or
    it is archived or deleted. A lease that ran out unnoticed is renewed.
    """
    _allowed(connection, "extend")
    table, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            table,
            f"UPDATE {table.qualified} AS q"  # noqa: S608 quoted name of a checked queue
            " SET vt = clock_timestamp() + make_interval(secs => $3::double precision)"
            " WHERE q.msg_id = $1 AND q.read_ct = $2"
            " RETURNING q.msg_id",
            message.msg_id,
            message.read_ct,
            float(vt),
            op="update",
        )
    return bool(rows)


async def release(connection: Any, queue: str, messages: Sequence[QueueMessage]) -> int:
    """Make ``messages``, as :func:`read` returned them, visible again at once.

    One statement. A message's ``read_ct`` identifies the claim: every claim
    raises it and nothing lowers it. So a message that somebody else claimed
    after this lease ran out is left alone, as is one already archived or
    deleted. ``read_ct`` keeps counting claims; a release is no failed attempt
    (those are counted in the message body). Returns how many were released.
    """
    _allowed(connection, "release")
    table, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            table,
            f"UPDATE {table.qualified} AS q SET vt = clock_timestamp()"  # noqa: S608 quoted name of a checked queue
            " FROM unnest($1::bigint[], $2::integer[]) AS claim(msg_id, read_ct)"
            " WHERE q.msg_id = claim.msg_id AND q.read_ct = claim.read_ct"
            " RETURNING q.msg_id",
            [message.msg_id for message in messages],
            [message.read_ct for message in messages],
            op="update",
        )
    return len(rows)


async def holds(connection: Any, queue: str, message: Mapping[str, Any]) -> bool:
    """Whether a message with these parts is on the queue: waiting, or claimed and not done."""
    _allowed(connection, "holds")
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        return bool(
            await connection.fetchval(
                f"SELECT EXISTS (SELECT 1 FROM {messages.qualified}"  # noqa: S608 quoted name of a checked queue
                " WHERE message @> $1::jsonb)",
                _json_text(message),
            )
        )


async def archive(connection: Any, queue: str, msg_id: int) -> bool:
    """Move message ``msg_id`` to the archive table; ``False`` when there is none.

    One statement: the delete and the archive insert commit together.
    """
    _allowed(connection, "archive")
    messages, archived = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            "WITH moved AS ("  # noqa: S608 quoted names of a checked queue
            f" DELETE FROM {messages.qualified} WHERE msg_id = $1"
            " RETURNING msg_id, read_ct, enqueued_at, vt, message)"
            f" INSERT INTO {archived.qualified} (msg_id, read_ct, enqueued_at, vt, message)"
            " SELECT msg_id, read_ct, enqueued_at, vt, message FROM moved"
            " RETURNING msg_id",
            msg_id,
            op="delete",
        )
    return bool(rows)


async def delete(connection: Any, queue: str, msg_id: int) -> bool:
    """Delete message ``msg_id`` without archiving; ``False`` when there is none."""
    _allowed(connection, "delete")
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        return await delete_row(connection, messages, msg_id) is not None


async def pop(connection: Any, queue: str) -> QueueMessage | None:
    """Read and delete the oldest visible message of ``queue`` (``None`` when empty).

    For ops tooling: no visibility lease and no ``read_ct`` bump, the row
    is gone. One statement, ``FOR UPDATE SKIP LOCKED`` like :func:`read`.
    """
    _allowed(connection, "pop")
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            "WITH candidate AS ("  # noqa: S608 quoted name of a checked queue
            f" SELECT c.msg_id FROM {messages.qualified} AS c"
            " WHERE c.vt <= clock_timestamp()"
            " ORDER BY c.msg_id LIMIT 1 FOR UPDATE SKIP LOCKED)"
            f" DELETE FROM {messages.qualified} AS q USING candidate"
            " WHERE q.msg_id = candidate.msg_id"
            " RETURNING q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message",
            op="delete",
        )
    return QueueMessage.from_row(rows[0]) if rows else None
