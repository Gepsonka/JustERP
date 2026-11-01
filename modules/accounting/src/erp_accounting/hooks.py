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
from erp_accounting.posting import ACCOUNT, FISCAL_PERIOD, JOURNAL_ENTRY

__all__ = [
    "guard_account_delete",
    "guard_fiscal_period_dates",
    "guard_journal_entry_draft_owner",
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


async def guard_journal_entry_draft_owner(doc: Any, ctx: Any) -> None:
    """Refuse edits of another user's draft (issue #59 review).

    The permission matrix promises draft edits stay with managers:
    ``if_owner`` write grants cover the generic paths, and this hook
    closes the rest — a non-manager changing a draft they do not own
    fails with a clear error naming the rule. Managers, Tenant Admins
    and the owner pass; submitted documents are frozen by the lifecycle
    guard regardless.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None or not isinstance(doc, dict):
        return
    stored = await connection.fetchrow(
        "SELECT owner_id, docstatus FROM accounting.journal_entry"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if stored is None or int(stored["docstatus"]) != 0:
        return
    engine = getattr(ctx, "engine", None)
    roles = tuple(getattr(engine, "roles", None) or ())
    if "Tenant Admin" in roles or "Accounts Manager" in roles:
        return
    user_id = getattr(ctx, "user_id", None)
    try:
        caller = UUID(str(user_id)) if user_id is not None else None
    except (ValueError, TypeError):
        caller = None
    owner = stored["owner_id"]
    owner_id = UUID(str(owner)) if owner is not None else None
    if caller is None or caller != owner_id:
        raise errors.ValidationError(
            f"Invalid {JOURNAL_ENTRY} document: only its owner or a manager may edit this draft",
            field_errors=[{"field": "owner_id", "message": "draft edits stay with managers"}],
        )


async def validate_account(doc: Any, ctx: Any) -> None:
    """Refuse account trees that loop, and reshaping posted accounts.

    Runs on create and update with the merged document: unchanged parents
    skip, changed ones walk the ancestor chain inside the transaction,
    and a new parent must be a group account of the same tenant. Once
    an account has ledger postings, flipping `is_group` or `root_type`
    is refused (create a new account instead). Link existence and tenant
    scope are enforced by the write path; the database trigger re-checks
    whatever slips past here, so these are the clear early errors, not
    the final guard.
    """
    if not isinstance(doc, dict):
        return
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is not None and ("is_group" in doc or "root_type" in doc):
        posted = await connection.fetchval(
            "SELECT 1 FROM accounting.gl_entry WHERE tenant_id = $1 AND account = $2 LIMIT 1",
            tenant_id,
            document_id,
        )
        if posted is not None:
            stored = await connection.fetchrow(
                "SELECT is_group, root_type FROM accounting.account"
                " WHERE id = $1 AND tenant_id = $2",
                document_id,
                tenant_id,
            )
            if stored is not None:
                if "is_group" in doc and bool(doc["is_group"]) != bool(stored["is_group"]):
                    raise errors.ValidationError(
                        f"Invalid {ACCOUNT} document: a posted account cannot change group state",
                        field_errors=[
                            {
                                "field": "is_group",
                                "message": "posted accounts keep their shape",
                            }
                        ],
                    )
                if "root_type" in doc and doc["root_type"] != stored["root_type"]:
                    raise errors.ValidationError(
                        f"Invalid {ACCOUNT} document: a posted account cannot change root type",
                        field_errors=[
                            {
                                "field": "root_type",
                                "message": "posted accounts keep their shape",
                            }
                        ],
                    )
    if "parent_account" not in doc:
        return
    parent = doc.get("parent_account")
    if parent is None:
        return
    try:
        parent_id = UUID(str(parent))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: parent_account is not a valid id",
            field_errors=[{"field": "parent_account", "message": "not a valid id"}],
        ) from exc
    parent_row = await connection.fetchrow(
        "SELECT is_group FROM accounting.account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        parent_id,
        tenant_id,
    )
    if parent_row is None:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: parent_account is unknown in this tenant",
            field_errors=[{"field": "parent_account", "message": "parent is unknown or deleted"}],
        )
    if not bool(parent_row["is_group"]):
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: the parent must be a group account",
            field_errors=[{"field": "parent_account", "message": "only groups parent children"}],
        )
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


async def guard_account_delete(doc: Any, ctx: Any) -> None:
    """Refuse deleting an account with postings or children (issue #59 review).

    Runs before delete with a clear error: posted accounts are disabled,
    never deleted, and groups keep their children. The database trigger
    re-checks whatever slips past here.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        return
    posted = await connection.fetchval(
        "SELECT 1 FROM accounting.gl_entry WHERE tenant_id = $1 AND account = $2 LIMIT 1",
        tenant_id,
        document_id,
    )
    if posted is not None:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: an account with postings cannot be deleted",
            field_errors=[{"field": "account_code", "message": "disable it instead"}],
        )
    children = await connection.fetchval(
        "SELECT 1 FROM accounting.account"
        " WHERE tenant_id = $1 AND parent_account = $2 AND deleted_at IS NULL LIMIT 1",
        tenant_id,
        document_id,
    )
    if children is not None:
        raise errors.ValidationError(
            f"Invalid {ACCOUNT} document: an account with children cannot be deleted",
            field_errors=[{"field": "parent_account", "message": "move the children first"}],
        )


async def guard_fiscal_period_dates(doc: Any, ctx: Any) -> None:
    """Refuse changing the dates of a closed period (issue #59 review).

    Closing state itself is read-only in metadata with no generic
    create/delete grants; this closes the remaining gap (date edits on
    closed rows) with a clear error. The database trigger re-checks.
    """
    if not isinstance(doc, dict):
        return
    if "start_date" not in doc and "end_date" not in doc:
        return
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        return
    shut = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_period"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL AND is_closed",
        document_id,
        tenant_id,
    )
    if shut is not None:
        raise errors.ValidationError(
            f"Invalid {FISCAL_PERIOD} document: a closed period cannot change dates",
            field_errors=[{"field": "start_date", "message": "reopen the period first"}],
        )
