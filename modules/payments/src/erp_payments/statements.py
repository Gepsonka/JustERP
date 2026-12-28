"""Deleting a bank statement with its lines (issue #590).

A statement that was imported in the wrong way, or into the wrong bank account,
goes with all of its lines. It stays as long as one of them has a payment:
matched, or created from the line and still open.
"""

from __future__ import annotations

from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.permissions import can
from erp_core.sdk import EngineHandle, delete_where, ensure_document_right, permission_bundle
from erp_core.sdk.query import sees_every_row

from erp_payments import matching
from erp_payments.documents import BANK_STATEMENT_LINE, STATEMENT_LINE_TABLE

__all__ = ["delete_statement_lines"]


async def _may_delete_any_line(engine: EngineHandle) -> bool:
    """Whether no line can differ from the others, so that 1,000 need no question each."""
    grants = await permission_bundle(engine, BANK_STATEMENT_LINE)
    return can(
        grants,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=BANK_STATEMENT_LINE,
        right="delete",
    ) and await sees_every_row(engine, BANK_STATEMENT_LINE)


async def delete_statement_lines(engine: EngineHandle, statement_id: UUID) -> None:
    """Delete the lines of a statement that the caller holds the lock of.

    The lines are locked before the payments are looked at, so a match or a
    payment that is being made from one of them is either seen or finds no line.
    """
    connection = engine.tx.connection
    lines = await connection.fetch(
        "SELECT * FROM payments.bank_statement_line"
        " WHERE tenant_id = $1 AND statement = $2 ORDER BY id FOR UPDATE",
        engine.tenant_id,
        statement_id,
    )
    if not await _may_delete_any_line(engine):
        for line in lines:
            await ensure_document_right(engine, BANK_STATEMENT_LINE, "delete", dict(line))
    count = await matching.lines_with_payment(
        connection, tenant_id=engine.tenant_id, statement_id=statement_id
    )
    if count:
        raise errors.ConflictError(
            f"The statement cannot be deleted: {count} of its lines have a payment",
            code="payments.error.statement_in_use",
            params={"count": count},
        )
    try:
        await delete_where(
            connection,
            STATEMENT_LINE_TABLE,
            {"statement": statement_id},
            tenant_id=engine.tenant_id,
        )
    except (asyncpg.ForeignKeyViolationError, asyncpg.RestrictViolationError) as exc:
        raise errors.ConflictError(
            "The statement cannot be deleted: other records still link to its lines"
        ) from exc
