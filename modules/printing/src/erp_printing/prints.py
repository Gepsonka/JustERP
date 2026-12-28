"""How a print waits and how it ends (issue #461).

A single print (``printing.print_job``) and a batch or list
(``printing.print_batch``) live the same life: ``queued``, then ``done`` or
``failed``. What they show waits apart from them in ``printing.print_input``
and is deleted in the transaction that ends the print. It is a table of its
own because everything on an audited row stays in the audit trail for ever,
and because the audit registration of an entity table cannot promise to leave
a column out: the metadata sync renews it without asking the module.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final, Literal, get_args
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.sdk import (
    NOW,
    In,
    Increment,
    Table,
    audit_table,
    delete,
    delete_where,
    insert,
    queue_send,
    register_document_rules,
    update,
    update_where,
)
from erp_core.time_zones import current_zone

__all__ = [
    "BATCH_JOB",
    "BATCH_WAIT_MINUTES",
    "FAILURE_REASONS",
    "PRINT_BATCH",
    "PRINT_INPUT",
    "PRINT_JOB",
    "PRINT_QUEUE",
    "RENDER_JOB",
    "WAIT_MINUTES",
    "AnonymizingError",
    "FailedPrint",
    "FailureReason",
    "PrintStoppedError",
    "claim_print",
    "end_overdue",
    "end_print",
    "end_waiting",
    "failed_with_files",
    "forget_orphaned_input",
    "hold_off_anonymization",
    "keep_input",
    "mark_files_gone",
    "queue_print",
    "refuse_changes",
    "seconds_waited",
    "take_input",
]

logger = logging.getLogger(__name__)

#: Why a print failed, as stored and as the API returns it. The client has the
#: words (``printing.jobs.error.*``); the text of an exception can quote the
#: document, so it is never stored.
type FailureReason = Literal[
    "template_error",
    "too_heavy",
    "out_of_memory",
    "crashed",
    "unavailable",
    "no_file",
    "expired",
]
#: The same as values. The choices in the metadata and the texts must match (tested).
FAILURE_REASONS: Final[tuple[str, ...]] = get_args(FailureReason.__value__)

#: After this a waiting print is given up. The attempts take minutes; the rest
#: is for a queue that is behind or a worker that was down.
WAIT_MINUTES: Final = 30
#: The same for batches and lists: a company's are made one after the other.
BATCH_WAIT_MINUTES: Final = 180

#: Where the worker finds the prints, and the jobs that make them.
PRINT_QUEUE: Final = "long"
RENDER_JOB: Final = "printing.render_pdf"
BATCH_JOB: Final = "printing.render_batch"

PRINT_JOB: Final = Table(
    "printing.print_job",
    columns=(
        "name",
        "format_id",
        "entity_key",
        "document_id",
        "document_version",
        "format_version",
        "shown_fields",
        "status",
        "requested_by",
        "owner_id",
        "pdf_key",
        "pdf_size",
        "error",
        "finished_at",
        "files_gone_at",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
PRINT_BATCH: Final = Table(
    "printing.print_batch",
    columns=(
        "name",
        "entity_key",
        "format_id",
        "format_version",
        "mode",
        "status",
        "total",
        "done_count",
        "document_ids",
        "shown_fields",
        "list_columns",
        "result_key",
        "result_size",
        "result_mime",
        "error",
        "finished_at",
        "files_gone_at",
        "requested_by",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
# Not an entity, but document-shaped: it keeps the kernel's draft-only
# delete and version bump the platform triggers gave it (issue #358).
register_document_rules(PRINT_BATCH, lifecycle=True, version=True)
# A batch is no metadata entity: audit it explicitly, as every entity table is.
audit_table(PRINT_BATCH)

PRINT_INPUT: Final = Table(
    "printing.print_input", columns=("print_id", "content", "created_at"), key=("print_id",)
)

_WAITING: Final = ("queued", "rendering")


#: What new prints and an anonymization lock: the row that says the tenant has
#: Printing. It is there for whoever prints, and nobody else waits for it but a
#: change of the module itself. The tenant's own row would be there too, but
#: tree and fiscal year changes lock that one.
_GATE_SQL: Final = "SELECT 1 FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'printing'"
#: Whoever waits longer for a lock gives up: it holds a database connection
#: meanwhile, and a run lasts as long as its slowest storage call.
_LOCK_WAIT: Final = "2s"


class AnonymizingError(Exception):
    """An anonymization holds what is needed, and takes longer than :data:`_LOCK_WAIT`."""


@asynccontextmanager
async def _short_lock_wait(connection: Any) -> AsyncIterator[None]:
    """Inside, a statement that waits too long for a lock raises :class:`AnonymizingError`.

    That undoes what happened inside, and the setting with it.
    """
    try:
        async with connection.transaction():
            before = await connection.fetchval("SELECT current_setting('lock_timeout')")
            set_wait = "SELECT set_config('lock_timeout', $1, true)"
            await connection.execute(set_wait, _LOCK_WAIT)
            yield
            await connection.execute(set_wait, before)
    except asyncpg.LockNotAvailableError as exc:
        raise AnonymizingError from exc


async def hold_off_anonymization(connection: Any, *, tenant_id: UUID) -> None:
    """Call before reading what a new print will show.

    Either the print is queued before an anonymization ends the waiting ones,
    and is ended with them, or it waits here and reads the new values; a 409
    when the run takes longer than :data:`_LOCK_WAIT`. Prints do not wait for
    each other.
    """
    try:
        async with _short_lock_wait(connection):
            await connection.execute(f"{_GATE_SQL} FOR SHARE", tenant_id)
    except AnonymizingError as exc:
        busy = errors.ConflictError(
            "Personal data is being anonymized. Try again shortly.",
            code="printing.error.anonymizing",
        )
        # For the client, which has the words in the person's language.
        busy.details = {"reason": "anonymizing", "retryable": True}
        raise busy from exc


async def keep_input(
    connection: Any, *, tenant_id: UUID, print_id: UUID, content: Mapping[str, Any]
) -> None:
    """Keep what a queued print shows until it ends, and in whose time zone."""
    kept = json.dumps({**content, "time_zone": current_zone().key}, default=str)
    await insert(
        connection,
        PRINT_INPUT,
        {"print_id": print_id, "content": kept, "created_at": NOW},
        tenant_id=tenant_id,
    )


async def refuse_changes(doc: dict[str, Any], ctx: Any) -> None:
    """The hook that keeps print jobs out of the record API, whatever a role allows.

    The file of a job is judged by its row, so nobody writes one by hand. The
    printing API and the worker write the table itself, past the hooks.
    """
    del doc, ctx
    raise errors.PermissionDenied("Print jobs cannot be created, changed or deleted.")


async def claim_print(
    connection: Any, table: Table, *, print_id: UUID, tenant_id: UUID
) -> tuple[Any, Any] | None:
    """Take a queued print: its row and what it shows; ``None`` when it is taken or ended.

    The claim is part of the worker's transaction: an attempt that fails or is
    cut off leaves the print ``queued``. An anonymization may hold the row:
    :class:`AnonymizingError` then, at once, instead of keeping the worker busy.
    One that started while the worker made the print holds only its input.
    """
    try:
        # Only the row: what else the update waits for, such as the audit trail,
        # says nothing of an anonymization. A savepoint, for the pause to be read.
        async with connection.transaction():
            await connection.execute(
                f"SELECT 1 FROM {table.name}"  # noqa: S608 - one of the two tables above
                " WHERE tenant_id = $1 AND id = $2 FOR NO KEY UPDATE NOWAIT",
                tenant_id,
                print_id,
            )
        # Only looked at: whoever deletes the input must not wait for this print.
        looking = connection.transaction()
        await looking.start()
        try:
            await connection.execute(
                "SELECT 1 FROM printing.print_input"
                " WHERE tenant_id = $1 AND print_id = $2 FOR KEY SHARE NOWAIT",
                tenant_id,
                print_id,
            )
        finally:
            await looking.rollback()
    except asyncpg.LockNotAvailableError as exc:
        raise AnonymizingError from exc
    row = await update(
        connection,
        table,
        print_id,
        {"status": "rendering", "modified_at": NOW},
        where={"status": "queued", "deleted_at": None},
        tenant_id=tenant_id,
    )
    if row is None:
        return None
    content = await connection.fetchval(
        "SELECT content FROM printing.print_input WHERE tenant_id = $1 AND print_id = $2",
        tenant_id,
        print_id,
    )
    return row, None if content is None else json.loads(content)


async def seconds_waited(
    connection: Any, table: Table, *, print_id: UUID, tenant_id: UUID
) -> float:
    """How long ago the print was asked for."""
    waited = await connection.fetchval(
        "SELECT extract(epoch FROM clock_timestamp() - created_at)::float8"  # noqa: S608
        f" FROM {table.name} WHERE tenant_id = $1 AND id = $2",  # one of the two tables above
        tenant_id,
        print_id,
    )
    return float(waited or 0)


async def queue_print(connection: Any, handler: str, *, print_id: UUID, tenant_id: UUID) -> None:
    """Have the worker make a print, once the caller's transaction commits.

    On the ``long`` queue: there a print waits for its own company's prints of
    the same kind, and for nobody else's work.
    """
    body = {
        "handler": handler,
        "tenant_id": str(tenant_id),
        "payload": {"args": [str(print_id)]},
    }
    await queue_send(connection, PRINT_QUEUE, body)


class PrintStoppedError(Exception):
    """What the print shows was taken away while it waited or was being made."""


async def take_input(connection: Any, *, tenant_id: UUID, print_id: UUID) -> None:
    """Delete the input of a print whose file is ready, right before storing it.

    Whoever deletes the input decides: :func:`end_waiting` cannot change a row
    the worker holds, but once it took the input, no file may appear any more.
    Until its run has ended nobody knows whether it did: :class:`AnonymizingError`.
    """
    async with _short_lock_wait(connection):
        taken = await delete(connection, PRINT_INPUT, print_id, tenant_id=tenant_id)
    if taken is None:
        raise PrintStoppedError


async def end_print(
    connection: Any, table: Table, *, print_id: UUID, tenant_id: UUID, values: dict[str, Any]
) -> None:
    """End a waiting print with ``values`` and forget what it showed.

    An anonymization may be deleting the input right now. The print ends all the
    same: the run deletes it, or fails, and :func:`forget_orphaned_input` does.
    """
    await update(
        connection,
        table,
        print_id,
        {**values, "finished_at": NOW, "modified_at": NOW, "version": Increment(1)},
        where={"status": In(_WAITING), "deleted_at": None},
        tenant_id=tenant_id,
    )
    with contextlib.suppress(AnonymizingError):
        async with _short_lock_wait(connection):
            await delete(connection, PRINT_INPUT, print_id, tenant_id=tenant_id)


async def end_overdue(
    connection: Any, table: Table, *, tenant_id: UUID, print_id: UUID | None = None
) -> list[UUID]:
    """End the prints (or the one) that waited longer than they may (:data:`WAIT_MINUTES`).

    An attempt that is cut off, by a timeout or because the worker died, is
    rolled back and cannot write down that it failed.
    """
    minutes = WAIT_MINUTES if table is PRINT_JOB else BATCH_WAIT_MINUTES
    ended = await _give_up(
        connection, table, tenant_id=tenant_id, minutes=minutes, print_id=print_id
    )
    if ended:
        logger.warning("%d print(s) in %s waited too long and failed", len(ended), table.name)
    return ended


async def end_waiting(connection: Any, *, tenant_id: UUID) -> None:
    """End every print of the tenant that has no file yet, and forget what they show.

    For anonymization (the ``printing.end_waiting`` feature): a print of
    another document can show the person too, so all of them end. One that a
    worker is making right now stops in :func:`take_input`; when the worker is
    already storing the file, this waits for it. New prints are held off until
    the caller's transaction ends (:func:`hold_off_anonymization`).
    """
    await connection.execute(f"{_GATE_SQL} FOR NO KEY UPDATE", tenant_id)
    for table in (PRINT_JOB, PRINT_BATCH):
        await _give_up(connection, table, tenant_id=tenant_id, minutes=None)
    await delete_where(connection, PRINT_INPUT, {}, tenant_id=tenant_id)


async def _give_up(
    connection: Any,
    table: Table,
    *,
    tenant_id: UUID,
    minutes: int | None,
    print_id: UUID | None = None,
) -> list[UUID]:
    """End what waited for ``minutes``, or all; what a worker is busy with is left alone."""
    rows = await connection.fetch(
        f"SELECT id FROM {table.name}"  # noqa: S608 - one of the two tables above
        " WHERE tenant_id = $1 AND status IN ('queued', 'rendering') AND deleted_at IS NULL"
        " AND ($2::int IS NULL OR created_at <= now() - make_interval(mins => $2))"
        " AND ($3::uuid IS NULL OR id = $3) FOR UPDATE SKIP LOCKED",
        tenant_id,
        minutes,
        print_id,
    )
    ended = [UUID(str(row["id"])) for row in rows]
    for waiting in ended:
        await end_print(
            connection,
            table,
            print_id=waiting,
            tenant_id=tenant_id,
            values={"status": "failed", "error": "expired"},
        )
    return ended


@dataclass(frozen=True, slots=True)
class FailedPrint:
    """A failed print whose files may still be in the storage."""

    id: UUID
    #: No upload of it can still be under way.
    settled: bool


async def failed_with_files(connection: Any, table: Table, *, tenant_id: UUID) -> list[FailedPrint]:
    """Failed prints not marked by :func:`mark_files_gone`, the oldest first, a few hundred."""
    rows = await connection.fetch(
        "SELECT id, finished_at < now() - interval '1 hour' AS settled"  # noqa: S608
        f" FROM {table.name}"  # one of the two tables above
        " WHERE tenant_id = $1 AND status = 'failed' AND files_gone_at IS NULL"
        " ORDER BY finished_at LIMIT 300",
        tenant_id,
    )
    return [FailedPrint(UUID(str(row["id"])), bool(row["settled"])) for row in rows]


async def mark_files_gone(
    connection: Any, table: Table, *, tenant_id: UUID, print_ids: Collection[UUID]
) -> None:
    """Write down that the storage holds nothing of these prints any more."""
    if print_ids:
        await update_where(
            connection,
            table,
            {"files_gone_at": NOW},
            {"id": In(list(print_ids))},
            tenant_id=tenant_id,
        )


async def forget_orphaned_input(connection: Any, *, tenant_id: UUID) -> int:
    """Delete input whose print is gone, for example a job deleted while it waited."""
    rows = await connection.fetch(
        "SELECT i.print_id FROM printing.print_input AS i"
        " WHERE i.tenant_id = $1 AND i.created_at < now() - make_interval(mins => $2)"
        " AND NOT EXISTS (SELECT 1 FROM printing.print_job AS j WHERE j.tenant_id = $1"
        " AND j.id = i.print_id AND j.status IN ('queued', 'rendering') AND j.deleted_at IS NULL)"
        " AND NOT EXISTS (SELECT 1 FROM printing.print_batch AS b WHERE b.tenant_id = $1"
        " AND b.id = i.print_id AND b.status IN ('queued', 'rendering') AND b.deleted_at IS NULL)",
        tenant_id,
        WAIT_MINUTES,
    )
    if rows:
        await delete_where(
            connection,
            PRINT_INPUT,
            {"print_id": In([row["print_id"] for row in rows])},
            tenant_id=tenant_id,
        )
    return len(rows)
