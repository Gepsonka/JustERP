"""Stock posting: submit-time validation plus ledger writes (issue #50).

Submitting a Stock Entry posts its lines through
:func:`erp_core.ledger.post_entries` in the same transaction (receipt
+qty to the target, issue -qty from the source, transfer -qty from the
source and +qty to the target atomically); a posting that would drive a
Bin negative is refused with a clear error and nothing is posted.
Cancelling appends reversals through
:func:`erp_core.ledger.reverse_entries` (idempotent).

All functions take an explicit tenant-scoped engine connection and never
commit: the submit/cancel pipeline owns the transaction, so a refusal
rolls everything back together (``ARCHITECTURE.md`` §20).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import LedgerEntry, LedgerReversal, post_entries, reverse_entries
from erp_core.services import get_service_registry

__all__ = [
    "ENTRY_ISSUE",
    "ENTRY_RECEIPT",
    "ENTRY_TRANSFER",
    "ITEM",
    "STOCK_ENTRY",
    "STOCK_ENTRY_LINE",
    "STOCK_LEDGER",
    "WAREHOUSE",
    "StockLine",
    "build_ledger_entries",
    "post_stock_entry",
    "reverse_stock_entry",
    "validate_stock_lines",
]

#: Entity keys owned by this module.
STOCK_ENTRY: Final = "inventory.StockEntry"
STOCK_ENTRY_LINE: Final = "inventory.StockEntryLine"
STOCK_LEDGER: Final = "inventory.StockLedgerEntry"
ITEM: Final = "inventory.Item"
WAREHOUSE: Final = "inventory.Warehouse"
#: Feature and service that own units of measure (``masterdata``).
UOM_SERVICE: Final = "masterdata.uom"

#: Stock Entry types (``entry_type`` select choices).
ENTRY_RECEIPT: Final = "Receipt"
ENTRY_ISSUE: Final = "Issue"
ENTRY_TRANSFER: Final = "Transfer"


@dataclass(frozen=True, slots=True)
class StockLine:
    """One validated movement line, ready to post."""

    item_id: UUID
    qty: Decimal
    source_id: UUID | None
    target_id: UUID | None


async def _entry_row(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> dict[str, Any]:
    """Load the Stock Entry row tenant-scoped (404 for foreign rows)."""
    row = await connection.fetchrow(
        "SELECT id, entry_type, posting_date, docstatus"
        " FROM inventory.stock_entry WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        entry_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {STOCK_ENTRY} document {entry_id}")
    return dict(row)


async def _line_rows(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> list[dict[str, Any]]:
    """Load the entry's lines in posting order."""
    rows = await connection.fetch(
        "SELECT item, qty, source_warehouse, target_warehouse"
        " FROM inventory.stock_entry_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        entry_id,
    )
    return [dict(row) for row in rows]


async def _master_ok(
    connection: asyncpg.Connection,
    table: str,
    *,
    tenant_id: UUID,
    master_id: UUID,
) -> dict[str, Any] | None:
    """Load a live Item/Warehouse row tenant-scoped (``None`` when gone)."""
    row = await connection.fetchrow(
        f"SELECT id, disabled FROM {table} WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        master_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


async def validate_stock_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entry_id: UUID,
    validate_uom: bool = False,
    services: Any = None,
) -> tuple[str, list[StockLine]]:
    """Validate a draft Stock Entry for posting (submit path).

    Checks the entry is a draft with at least one line, every line moves
    a positive quantity of a live, enabled stock item, and the warehouses
    match the entry type (receipt: target only, issue: source only,
    transfer: both and different). Linked masters are re-checked live:
    a draft outlives its masters, so submit refuses what the write path
    accepted. Returns the entry type plus the validated lines.
    """
    entry = await _entry_row(connection, tenant_id=tenant_id, entry_id=entry_id)
    if int(entry["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{STOCK_ENTRY} {entry_id} is not a draft and cannot be posted",
            field_errors=[{"field": "docstatus", "message": "only drafts can be posted"}],
        )
    entry_type = str(entry["entry_type"])
    raw_lines = await _line_rows(connection, tenant_id=tenant_id, entry_id=entry_id)
    if not raw_lines:
        raise errors.ValidationError(
            f"{STOCK_ENTRY} needs at least one line to post",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    lines: list[StockLine] = []
    for index, raw in enumerate(raw_lines):
        where = f"lines[{index}]"
        try:
            item_id = UUID(str(raw["item"]))
        except (ValueError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.item is not a valid id",
                field_errors=[{"field": f"{where}.item", "message": "item is not a valid id"}],
            ) from exc
        item = await _master_ok(
            connection, "inventory.item", tenant_id=tenant_id, master_id=item_id
        )
        if item is None:
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.item points at an unknown item",
                field_errors=[{"field": f"{where}.item", "message": "item is unknown or deleted"}],
            )
        is_stock = await connection.fetchval(
            "SELECT is_stock_item FROM inventory.item WHERE id = $1 AND tenant_id = $2",
            item_id,
            tenant_id,
        )
        if not bool(is_stock):
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.item is not a stock item",
                field_errors=[
                    {"field": f"{where}.item", "message": "only stock items can be posted"}
                ],
            )
        if bool(item["disabled"]):
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.item is disabled",
                field_errors=[{"field": f"{where}.item", "message": "item is disabled"}],
            )
        try:
            qty = Decimal(str(raw["qty"]))
        except Exception as exc:
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.qty must be numeric",
                field_errors=[{"field": f"{where}.qty", "message": "qty must be numeric"}],
            ) from exc
        if qty <= 0:
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.qty must be positive",
                field_errors=[{"field": f"{where}.qty", "message": "qty must be positive"}],
            )
        source_id = _optional_uuid(raw["source_warehouse"], where, "source_warehouse")
        target_id = _optional_uuid(raw["target_warehouse"], where, "target_warehouse")
        if (
            source_id is not None
            and await _master_ok(
                connection, "inventory.warehouse", tenant_id=tenant_id, master_id=source_id
            )
            is None
        ):
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.source_warehouse is unknown",
                field_errors=[
                    {
                        "field": f"{where}.source_warehouse",
                        "message": "source warehouse is unknown or deleted",
                    }
                ],
            )
        if (
            target_id is not None
            and await _master_ok(
                connection, "inventory.warehouse", tenant_id=tenant_id, master_id=target_id
            )
            is None
        ):
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: {where}.target_warehouse is unknown",
                field_errors=[
                    {
                        "field": f"{where}.target_warehouse",
                        "message": "target warehouse is unknown or deleted",
                    }
                ],
            )
        for role, warehouse_id in (("source", source_id), ("target", target_id)):
            if warehouse_id is None:
                continue
            disabled = await connection.fetchval(
                "SELECT disabled FROM inventory.warehouse WHERE id = $1 AND tenant_id = $2",
                warehouse_id,
                tenant_id,
            )
            if bool(disabled):
                raise errors.ValidationError(
                    f"Invalid {STOCK_ENTRY} document: {where}.{role}_warehouse is disabled",
                    field_errors=[
                        {
                            "field": f"{where}.{role}_warehouse",
                            "message": "warehouse is disabled",
                        }
                    ],
                )
        if entry_type == ENTRY_RECEIPT:
            if target_id is None or source_id is not None:
                raise errors.ValidationError(
                    f"Invalid {STOCK_ENTRY} document:"
                    f" {where} of a Receipt needs a target warehouse and no source",
                    field_errors=[
                        {
                            "field": f"{where}.target_warehouse",
                            "message": "a Receipt line needs a target warehouse and no source",
                        }
                    ],
                )
        elif entry_type == ENTRY_ISSUE:
            if source_id is None or target_id is not None:
                raise errors.ValidationError(
                    f"Invalid {STOCK_ENTRY} document:"
                    f" {where} of an Issue needs a source warehouse and no target",
                    field_errors=[
                        {
                            "field": f"{where}.source_warehouse",
                            "message": "an Issue line needs a source warehouse and no target",
                        }
                    ],
                )
        elif entry_type == ENTRY_TRANSFER:
            if source_id is None or target_id is None:
                raise errors.ValidationError(
                    f"Invalid {STOCK_ENTRY} document: {where} of a Transfer needs both warehouses",
                    field_errors=[
                        {
                            "field": f"{where}.source_warehouse",
                            "message": "a Transfer line needs both a source and a target warehouse",
                        }
                    ],
                )
            if source_id == target_id:
                raise errors.ValidationError(
                    f"Invalid {STOCK_ENTRY} document:"
                    f" {where} of a Transfer needs two different warehouses",
                    field_errors=[
                        {
                            "field": f"{where}.target_warehouse",
                            "message": "source and target warehouses must differ",
                        }
                    ],
                )
        else:  # pragma: no cover - the select choices close this at the write path
            raise errors.ValidationError(
                f"Invalid {STOCK_ENTRY} document: unknown entry type {entry_type!r}",
                field_errors=[{"field": "entry_type", "message": "unknown entry type"}],
            )
        lines.append(StockLine(item_id=item_id, qty=qty, source_id=source_id, target_id=target_id))
    if validate_uom:
        await _validate_uom_codes(connection, tenant_id=tenant_id, lines=lines, services=services)
    return entry_type, lines


def _optional_uuid(value: Any, where: str, field: str) -> UUID | None:
    """Coerce an optional warehouse link (400 with the row field)."""
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {STOCK_ENTRY} document: {where}.{field} is not a valid id",
            field_errors=[{"field": f"{where}.{field}", "message": "warehouse is not a valid id"}],
        ) from exc


async def _validate_uom_codes(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    lines: list[StockLine],
    services: Any = None,
) -> None:
    """Check item UOM codes against ``masterdata.Uom`` (feature-gated).

    Runs only when the caller enabled ``masterdata.uom``; the check asks
    the ``masterdata.uom`` service (from ``services``, the hook's
    ``ctx.services``, else the process registry) for every code at once.
    Without the service items keep their plain-text UOM codes (§9.12).
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(UOM_SERVICE)
    if service is None:
        return
    wanted = {line.item_id for line in lines}
    codes = {
        str(row["uom"])
        for row in await connection.fetch(
            "SELECT uom FROM inventory.item WHERE tenant_id = $1 AND id = ANY($2)",
            tenant_id,
            list(wanted),
        )
        if row["uom"]
    }
    active = await service.active_symbols(connection, tenant_id=tenant_id, symbols=codes)
    missing = sorted(codes - set(active))
    if missing:
        code = missing[0]
        raise errors.ValidationError(
            f"Invalid {STOCK_ENTRY} document: UOM code {code!r} is not an active unit",
            field_errors=[{"field": "uom", "message": f"{code!r} is not an active unit"}],
        )


def build_ledger_entries(entry_type: str, lines: list[StockLine]) -> list[LedgerEntry]:
    """Map validated lines to ledger postings (transfer posts atomically).

    A transfer contributes its -qty (source) and +qty (target) legs in one
    ``post_entries`` call, so either both legs land or neither does — the
    books can never see half a transfer.
    """
    postings: list[LedgerEntry] = []
    for line in lines:
        if entry_type == ENTRY_RECEIPT:
            assert line.target_id is not None
            postings.append(
                LedgerEntry(
                    dimensions={"warehouse": line.target_id, "item": line.item_id},
                    amounts={"qty": line.qty},
                )
            )
        elif entry_type == ENTRY_ISSUE:
            assert line.source_id is not None
            postings.append(
                LedgerEntry(
                    dimensions={"warehouse": line.source_id, "item": line.item_id},
                    amounts={"qty": -line.qty},
                )
            )
        else:
            assert line.source_id is not None
            assert line.target_id is not None
            postings.append(
                LedgerEntry(
                    dimensions={"warehouse": line.source_id, "item": line.item_id},
                    amounts={"qty": -line.qty},
                )
            )
            postings.append(
                LedgerEntry(
                    dimensions={"warehouse": line.target_id, "item": line.item_id},
                    amounts={"qty": line.qty},
                )
            )
    return postings


async def post_stock_entry(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entry_id: UUID,
    validate_uom: bool = False,
    services: Any = None,
) -> list[UUID]:
    """Validate and post a draft Stock Entry (submit path, same transaction).

    A posting that would drive any Bin negative is refused with a clear
    error and nothing is posted: validation, inserts and the balance
    cache move in the caller's transaction.
    """
    entry_type, lines = await validate_stock_lines(
        connection,
        tenant_id=tenant_id,
        entry_id=entry_id,
        validate_uom=validate_uom,
        services=services,
    )
    return await post_entries(
        connection,
        tenant_id=tenant_id,
        entity_key=STOCK_LEDGER,
        source_entity=STOCK_ENTRY,
        source_id=entry_id,
        entries=build_ledger_entries(entry_type, lines),
    )


async def reverse_stock_entry(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> list[LedgerReversal]:
    """Append reversal entries for a cancelled Stock Entry (same transaction).

    Idempotent: a fully reversed source returns its existing reversals
    unchanged. A reversal that would drive a Bin negative is refused just
    like a posting.
    """
    return await reverse_entries(
        connection, tenant_id=tenant_id, source_entity=STOCK_ENTRY, source_id=entry_id
    )
