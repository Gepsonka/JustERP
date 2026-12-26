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

import json
import logging
from typing import Any, Final, Literal, get_args
from uuid import UUID

from erp_core.sdk import (
    NOW,
    In,
    Increment,
    Table,
    audit_table,
    delete,
    delete_where,
    insert,
    register_document_rules,
    update,
)

__all__ = [
    "FAILURE_REASONS",
    "PRINT_BATCH",
    "PRINT_INPUT",
    "PRINT_JOB",
    "WAIT_MINUTES",
    "FailureReason",
    "PrintStoppedError",
    "claim_print",
    "end_overdue",
    "end_print",
    "end_waiting",
    "forget_orphaned_input",
    "hold_off_anonymization",
    "keep_input",
    "recently_failed",
    "take_input",
]

logger = logging.getLogger(__name__)

#: Why a print failed, as stored and as the API returns it. The client has the
#: words (``printing.jobs.error.*``); the text of an exception can quote the
#: document, so it is never stored.
type FailureReason = Literal["template_error", "too_heavy", "unavailable", "no_file", "expired"]
#: The same as values. The choices in the metadata and the texts must match (tested).
FAILURE_REASONS: Final[tuple[str, ...]] = get_args(FailureReason.__value__)

#: After this a waiting print is given up. The attempts take minutes; the rest
#: is for a queue that is behind or a worker that was down.
WAIT_MINUTES: Final = 30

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
        "pdf_key",
        "pdf_size",
        "error",
        "finished_at",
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


async def hold_off_anonymization(connection: Any, *, tenant_id: UUID) -> None:
    """Call before reading what a new print will show.

    Either the print is queued before an anonymization ends the waiting ones,
    and is ended with them, or it waits here and reads the new values. Prints
    do not wait for each other. The tenant's row serves as the lock because it
    always exists; foreign keys to it are not held up.
    """
    await connection.execute("SELECT 1 FROM core.tenant WHERE id = $1 FOR SHARE", tenant_id)


async def keep_input(connection: Any, *, tenant_id: UUID, print_id: UUID, content: Any) -> None:
    """Keep what a queued print shows until it ends."""
    await insert(
        connection,
        PRINT_INPUT,
        {"print_id": print_id, "content": json.dumps(content, default=str), "created_at": NOW},
        tenant_id=tenant_id,
    )


async def claim_print(
    connection: Any, table: Table, *, print_id: UUID, tenant_id: UUID
) -> tuple[Any, Any] | None:
    """Take a queued print: its row and what it shows; ``None`` when it is taken or ended.

    The claim is part of the worker's transaction: an attempt that fails or is
    cut off leaves the print ``queued``.
    """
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


class PrintStoppedError(Exception):
    """What the print shows was taken away while it waited or was being made."""


async def take_input(connection: Any, *, tenant_id: UUID, print_id: UUID) -> None:
    """Delete the input of a print whose file is ready, right before storing it.

    Whoever deletes the input decides: :func:`end_waiting` cannot change a row
    the worker holds, but once it took the input, no file may appear any more.
    """
    if await delete(connection, PRINT_INPUT, print_id, tenant_id=tenant_id) is None:
        raise PrintStoppedError


async def end_print(
    connection: Any, table: Table, *, print_id: UUID, tenant_id: UUID, values: dict[str, Any]
) -> None:
    """End a waiting print with ``values`` and forget what it showed."""
    await update(
        connection,
        table,
        print_id,
        {**values, "finished_at": NOW, "modified_at": NOW, "version": Increment(1)},
        where={"status": In(_WAITING), "deleted_at": None},
        tenant_id=tenant_id,
    )
    await delete(connection, PRINT_INPUT, print_id, tenant_id=tenant_id)


async def end_overdue(
    connection: Any, table: Table, *, tenant_id: UUID, print_id: UUID | None = None
) -> list[UUID]:
    """End the prints (or the one) that waited longer than :data:`WAIT_MINUTES`.

    An attempt that is cut off, by a timeout or because the worker died, is
    rolled back and cannot write down that it failed.
    """
    ended = await _give_up(
        connection, table, tenant_id=tenant_id, minutes=WAIT_MINUTES, print_id=print_id
    )
    if ended:
        logger.warning("%d print(s) in %s waited too long and failed", len(ended), table.name)
    return ended


async def end_waiting(connection: Any, *, tenant_id: UUID) -> None:
    """End every print of the tenant that has no file yet, and forget what they show.

    For anonymization (the ``printing.end_waiting`` feature): a print of
    another document can show the person too, so all of them end. One that a
    worker is making right now stops in :func:`take_input`; when the worker is
    already storing the file, this waits for it. New prints wait until the
    caller's transaction ends (:func:`hold_off_anonymization`).
    """
    await connection.execute("SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE", tenant_id)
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


async def recently_failed(connection: Any, table: Table, *, tenant_id: UUID) -> list[UUID]:
    """The prints that failed within the last hour: longer than any upload lasts."""
    rows = await connection.fetch(
        f"SELECT id FROM {table.name}"  # noqa: S608 - one of the two tables above
        " WHERE tenant_id = $1 AND status = 'failed' AND finished_at > now() - interval '1 hour'",
        tenant_id,
    )
    return [UUID(str(row["id"])) for row in rows]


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
