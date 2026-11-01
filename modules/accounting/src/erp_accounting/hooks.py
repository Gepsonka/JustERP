"""Accounting lifecycle hooks: posting, reversal and guards (issue #59).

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

from erp_accounting import posting
from erp_accounting.posting import ACCOUNT, JOURNAL_ENTRY

__all__ = [
    "post_journal_entry_on_submit",
    "reverse_journal_entry_on_cancel",
    "validate_account",
    "validate_journal_entry_before_submit",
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
            f"{JOURNAL_ENTRY} hooks need the request transaction connection"
        )
    try:
        tenant_id = UUID(str(ctx.tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(
            f"{JOURNAL_ENTRY} hooks need a tenant-scoped context"
        ) from exc
    raw_document = getattr(ctx, "document_id", None)
    document_id = UUID(str(raw_document)) if raw_document is not None else None
    return connection, tenant_id, document_id


async def _currency_feature_available(ctx: Any) -> bool:
    """Whether ``masterdata.currency`` is available for this tenant (§9.12).

    Absent (or unreachable) reads as unavailable: currency codes stay
    plain ISO text and validation skips, instead of failing the submit.
    """
    features = getattr(ctx, "features", None)
    if features is None:
        return False
    return bool(await features.available("masterdata.currency"))


async def validate_journal_entry_before_submit(doc: Any, ctx: Any) -> None:
    """Validate the submitted Journal Entry before anything posts.

    Reads the stored lines in the submit transaction and runs the full
    posting validation (line presence, leaf enabled accounts, one-sided
    legs, a balanced voucher), so a refusal names the problem before the
    ledger is touched.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{JOURNAL_ENTRY} submit hook has no document id")
    await posting.validate_journal_lines(
        connection,
        tenant_id=tenant_id,
        entry_id=document_id,
        validate_currency=await _currency_feature_available(ctx),
    )


async def post_journal_entry_on_submit(doc: Any, ctx: Any) -> None:
    """Post the submitted Journal Entry's lines (same transaction)."""
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{JOURNAL_ENTRY} submit hook has no document id")
    await posting.post_journal_entry(
        connection,
        tenant_id=tenant_id,
        entry_id=document_id,
        validate_currency=await _currency_feature_available(ctx),
    )


async def reverse_journal_entry_on_cancel(doc: Any, ctx: Any) -> None:
    """Append reversal entries for a cancelled Journal Entry (same txn)."""
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{JOURNAL_ENTRY} cancel hook has no document id")
    await posting.reverse_journal_entry(connection, tenant_id=tenant_id, entry_id=document_id)


async def validate_account(doc: Any, ctx: Any) -> None:
    """Refuse account trees that loop (self-parent or an ancestor cycle).

    Runs on create and update with the merged document: unchanged parents
    skip, changed ones walk the ancestor chain inside the transaction.
    The database trigger re-checks whatever slips past here, so this is
    the clear early error, not the final guard.
    """
    if not isinstance(doc, dict) or "parent_account" not in doc:
        return
    parent = doc.get("parent_account")
    if parent is None:
        return
    connection, tenant_id, document_id = _request_state(ctx)
    try:
        parent_id = UUID(str(parent))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: parent_account is not a valid id",
            field_errors=[{"field": "parent_account", "message": "not a valid id"}],
        ) from exc
    if document_id is not None and parent_id == document_id:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: an account cannot be its own parent",
            field_errors=[
                {"field": "parent_account", "message": "an account cannot parent itself"}
            ],
        )
    seen = {document_id} if document_id is not None else set()
    current: UUID | None = parent_id
    while current is not None:
        if current in seen:
            raise errors.ValidationError(
                f"Invalid {ACCOUNT} document: parent accounts must not loop",
                field_errors=[
                    {"field": "parent_account", "message": "account ancestors must not loop"}
                ],
            )
        seen.add(current)
        current = await connection.fetchval(
            "SELECT parent_account FROM accounting.account"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            current,
            tenant_id,
        )
        current = UUID(str(current)) if current is not None else None
