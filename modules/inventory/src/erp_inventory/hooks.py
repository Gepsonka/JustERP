"""Inventory lifecycle hooks: posting, reversal and master-data guards (issue #50).

Posting runs in ``on_submit`` and reversal in ``before_cancel`` — both in
the document's transaction, so a refusal rolls the submit/cancel back
with the ledger writes. Validation that needs the stored lines runs in
``before_submit`` (the submit doc itself is minimal; lines are read from
the database), giving a clear error before anything posts.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core import errors

from erp_inventory import posting
from erp_inventory.posting import STOCK_ENTRY, WAREHOUSE

__all__ = [
    "post_stock_entry_on_submit",
    "reverse_stock_entry_on_cancel",
    "validate_stock_entry_before_submit",
    "validate_warehouse",
]


def _request_state(ctx: Any) -> tuple[Any, UUID, UUID | None]:
    """Connection, tenant and document id from a request hook context.

    Hooks run inside the request transaction (``ARCHITECTURE.md`` §10.3),
    so the engine connection keeps the ledger writes in the document's
    transaction. Anything else is a wiring bug with a clear message,
    never a silent second transaction.
    """
    engine = getattr(ctx, "engine", None)
    connection = getattr(engine, "tx", None)
    connection = getattr(connection, "connection", None)
    if connection is None:
        raise errors.IntegrationError(
            f"{STOCK_ENTRY} hooks need the request transaction connection"
        )
    try:
        tenant_id = UUID(str(ctx.tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{STOCK_ENTRY} hooks need a tenant-scoped context") from exc
    raw_document = getattr(ctx, "document_id", None)
    document_id = UUID(str(raw_document)) if raw_document is not None else None
    return connection, tenant_id, document_id


async def _uom_feature_available(ctx: Any) -> bool:
    """Whether ``masterdata.uom`` is available for this tenant (§9.12).

    Absent (or unreachable) reads as unavailable: the item UOM stays a
    plain code and validation skips, instead of failing the submit.
    """
    features = getattr(ctx, "features", None)
    if features is None:
        return False
    return bool(await features.available("masterdata.uom"))


async def validate_stock_entry_before_submit(doc: Any, ctx: Any) -> None:
    """Validate the submitted Stock Entry before anything posts.

    Reads the stored lines in the submit transaction and runs the full
    posting validation (line presence, positive quantities, per-type
    warehouses, live stock items, UOM codes when masterdata is present),
    so a refusal names the problem before the ledger is touched.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{STOCK_ENTRY} submit hook has no document id")
    await posting.validate_stock_lines(
        connection,
        tenant_id=tenant_id,
        entry_id=document_id,
        validate_uom=await _uom_feature_available(ctx),
        services=getattr(ctx, "services", None),
    )


async def post_stock_entry_on_submit(doc: Any, ctx: Any) -> None:
    """Post the ledger entries for a submitted Stock Entry (same transaction)."""
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{STOCK_ENTRY} submit hook has no document id")
    await posting.post_stock_entry(
        connection,
        tenant_id=tenant_id,
        entry_id=document_id,
        validate_uom=await _uom_feature_available(ctx),
        services=getattr(ctx, "services", None),
    )


async def reverse_stock_entry_on_cancel(doc: Any, ctx: Any) -> None:
    """Append reversal entries for a cancelled Stock Entry (same transaction)."""
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{STOCK_ENTRY} cancel hook has no document id")
    await posting.reverse_stock_entry(connection, tenant_id=tenant_id, entry_id=document_id)


async def validate_warehouse(doc: Any, ctx: Any) -> None:
    """Refuse warehouse trees that loop (self-parent or an ancestor cycle).

    Runs on create and update with the merged document: unchanged parents
    skip, changed ones walk the ancestor chain inside the transaction.
    Link existence and tenant scope are already enforced by the write
    path; this only guards the shape of the tree.
    """
    if not isinstance(doc, dict) or "parent_warehouse" not in doc:
        return
    parent = doc.get("parent_warehouse")
    if parent is None:
        return
    connection, tenant_id, document_id = _request_state(ctx)
    try:
        parent_id = UUID(str(parent))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {WAREHOUSE} document: parent_warehouse is not a valid id",
            field_errors=[{"field": "parent_warehouse", "message": "not a valid id"}],
        ) from exc
    if document_id is not None and parent_id == document_id:
        raise errors.ValidationError(
            f"Invalid {WAREHOUSE} document: a warehouse cannot be its own parent",
            field_errors=[
                {"field": "parent_warehouse", "message": "a warehouse cannot parent itself"}
            ],
        )
    seen = {document_id} if document_id is not None else set()
    current: UUID | None = parent_id
    while current is not None:
        if current in seen:
            raise errors.ValidationError(
                f"Invalid {WAREHOUSE} document: parent warehouses must not loop",
                field_errors=[
                    {"field": "parent_warehouse", "message": "warehouse ancestors must not loop"}
                ],
            )
        seen.add(current)
        current = await connection.fetchval(
            "SELECT parent_warehouse FROM inventory.warehouse"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            current,
            tenant_id,
        )
        current = UUID(str(current)) if current is not None else None
