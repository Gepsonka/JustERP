"""The job queue over plain tables (``ARCHITECTURE.md`` §13.3, issue #361).

One table pair per queue: ``queue.q_<name>`` holds the messages,
``queue.a_<name>`` the archived ones, and ``queue.queues`` lists the known
queues. Postgres keeps only the tables (epic #364); the operations that
used to be the ``queue.*`` SQL functions live here, with the same
semantics:

- :func:`send` enqueues a message, visible after ``delay_seconds`` (0: at
  once; a negative delay too);
- :func:`read` claims up to ``qty`` visible messages, oldest first, in one
  statement: ``FOR UPDATE SKIP LOCKED`` (concurrent consumers never get the
  same message), ``read_ct`` incremented, and the visibility pushed ``vt``
  seconds forward, so a message reappears if its consumer dies before
  archiving it. The lease runs on the wall clock (``clock_timestamp()``),
  not the transaction time, so it expires even inside a long transaction;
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
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, Final

import asyncpg

from erp_core.data.writes import Table, raw_write, upsert
from erp_core.data.writes import delete as delete_row

__all__ = [
    "MAX_QUEUE_NAME_LENGTH",
    "QueueError",
    "QueueMessage",
    "archive",
    "create_queue",
    "delete",
    "pop",
    "read",
    "send",
    "valid_queue_name",
]

#: Longest queue name: ``q_``/``a_`` plus the name stays under Postgres's
#: 63-byte identifier cap (the ``queue.queues`` CHECK holds the same rule).
MAX_QUEUE_NAME_LENGTH: Final = 47

_NAME: Final = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

#: The registry of known queues.
QUEUES: Final = Table("queue.queues", columns=("created_at",), key=("name",), tenant_column=None)

_MESSAGE_COLUMNS: Final = ("read_ct", "enqueued_at", "vt", "message")


#: The statements the typed write API cannot express; ``{q}`` is the message
#: table, ``{a}`` the archive table (quoted identifiers of a checked name).
_SEND: Final = (
    "INSERT INTO {q} (vt, message)"
    " VALUES (clock_timestamp() + make_interval(secs => $1::double precision), $2::jsonb)"
    " RETURNING msg_id"
)
_READ: Final = (
    "WITH claimed AS ("
    " SELECT c.msg_id FROM {q} AS c"
    " WHERE c.vt <= clock_timestamp()"
    " ORDER BY c.msg_id LIMIT $1 FOR UPDATE SKIP LOCKED)"
    " UPDATE {q} AS q"
    " SET vt = clock_timestamp() + make_interval(secs => $2::double precision),"
    " read_ct = q.read_ct + 1"
    " FROM claimed WHERE q.msg_id = claimed.msg_id"
    " RETURNING q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message"
)
_ARCHIVE: Final = (
    "WITH moved AS ("
    " DELETE FROM {q} WHERE msg_id = $1"
    " RETURNING msg_id, read_ct, enqueued_at, vt, message)"
    " INSERT INTO {a} (msg_id, read_ct, enqueued_at, vt, message)"
    " SELECT msg_id, read_ct, enqueued_at, vt, message FROM moved"
    " RETURNING msg_id"
)
_POP: Final = (
    "WITH candidate AS ("
    " SELECT c.msg_id FROM {q} AS c"
    " WHERE c.vt <= clock_timestamp()"
    " ORDER BY c.msg_id LIMIT 1 FOR UPDATE SKIP LOCKED)"
    " DELETE FROM {q} AS q USING candidate"
    " WHERE q.msg_id = candidate.msg_id"
    " RETURNING q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message"
)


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
    messages = Table(
        f"queue.q_{name}", columns=_MESSAGE_COLUMNS, key=("msg_id",), tenant_column=None
    )
    archived = Table(
        f"queue.a_{name}",
        columns=(*_MESSAGE_COLUMNS, "archived_at"),
        key=("msg_id",),
        tenant_column=None,
    )
    return messages, archived


def _sql(template: str, queue: str) -> str:
    """``template`` for the (already checked) ``queue``."""
    messages, archived = _tables(queue)
    return template.format(q=messages.qualified, a=archived.qualified)


@contextmanager
def _known(name: str) -> Iterator[None]:
    """Report a queue whose tables do not exist as unknown."""
    try:
        yield
    except asyncpg.UndefinedTableError as exc:
        raise QueueError(f"unknown queue: {name!r}") from exc


def _json_text(message: Mapping[str, Any] | str) -> str:
    return message if isinstance(message, str) else json.dumps(dict(message))


async def create_queue(connection: Any, name: str) -> None:
    """Register ``name`` and create its tables, creating only what is missing.

    Re-running never touches existing tables or their messages; a missing
    table pair for a registered name is recreated. DDL: only the table
    owner (migrations, the CLI, tests) can call it.
    """
    _checked(name)
    messages, archived = _tables(name)
    await upsert(connection, QUEUES, {"name": name}, conflict=["name"], update=None)
    await connection.execute(
        f"CREATE TABLE IF NOT EXISTS {messages.qualified} ("
        " msg_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        " read_ct integer NOT NULL DEFAULT 0,"
        " enqueued_at timestamptz NOT NULL DEFAULT now(),"
        " vt timestamptz NOT NULL,"
        " message jsonb)"
    )
    await connection.execute(
        f"CREATE TABLE IF NOT EXISTS {archived.qualified} ("
        " msg_id bigint PRIMARY KEY,"
        " read_ct integer NOT NULL DEFAULT 0,"
        " enqueued_at timestamptz NOT NULL DEFAULT now(),"
        " archived_at timestamptz NOT NULL DEFAULT now(),"
        " vt timestamptz NOT NULL,"
        " message jsonb)"
    )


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
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            _sql(_SEND, queue),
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
    ``read_ct`` and ``vt``.
    """
    messages, _ = _tables(_checked(queue))
    if qty < 1:
        raise QueueError(f"qty must be positive, got {qty}")
    if vt < 0:
        raise QueueError(f"visibility timeout must not be negative, got {vt}")
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            _sql(_READ, queue),
            qty,
            float(vt),
            op="update",
        )
    return sorted((QueueMessage.from_row(row) for row in rows), key=lambda m: m.msg_id)


async def archive(connection: Any, queue: str, msg_id: int) -> bool:
    """Move message ``msg_id`` to the archive table; ``False`` when there is none.

    One statement: the delete and the archive insert commit together.
    """
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            _sql(_ARCHIVE, queue),
            msg_id,
            op="delete",
        )
    return bool(rows)


async def delete(connection: Any, queue: str, msg_id: int) -> bool:
    """Delete message ``msg_id`` without archiving; ``False`` when there is none."""
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        return await delete_row(connection, messages, msg_id) is not None


async def pop(connection: Any, queue: str) -> QueueMessage | None:
    """Read and delete the oldest visible message of ``queue`` (``None`` when empty).

    For ops tooling: no visibility lease and no ``read_ct`` bump, the row
    is gone. One statement, ``FOR UPDATE SKIP LOCKED`` like :func:`read`.
    """
    messages, _ = _tables(_checked(queue))
    with _known(queue):
        rows = await raw_write(
            connection,
            messages,
            _sql(_POP, queue),
            op="delete",
        )
    return QueueMessage.from_row(rows[0]) if rows else None
