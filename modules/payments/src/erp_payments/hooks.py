"""Payments lifecycle hooks: validation, posting and reconciliation locks.

All hooks run inside the document's transaction (``ARCHITECTURE.md``
§10.3): raising rolls the write back, so a refused allocation, a missing
advance account or a locked statement line leaves no trace.

Payment Entry submits post one voucher and move invoice outstanding
amounts through the ``invoicing.invoices`` service; cancelling appends
reversals and restores those amounts. A payment that is matched to a bank
statement line cannot be cancelled until those lines are un-matched: the
lines and the payment are locked in the same order the matching route
uses, so match-versus-cancel races serialize instead of deadlocking.
Bank statement lines are server-managed after import: a matched line
refuses edits/deletes (:mod:`erp_payments.guards` gives a manual line its
fingerprint).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.hooks import HookEvent
from erp_core.sdk import NOW, read_document, update, update_where

from erp_payments import matching, posting
from erp_payments.currency import valid_currency_code
from erp_payments.documents import (
    ADVANCE_ACCOUNT,
    ALLOCATION_TABLE,
    BANK_ACCOUNT,
    BANK_STATEMENT,
    BANK_STATEMENT_LINE,
    ENTRY_TABLE,
    EXCHANGE_GAIN_LOSS_ACCOUNT,
    INVOICE_ENTITIES,
    PAYMENT_ENTRY,
    PAYMENT_SETTINGS,
    allocation_rows,
    load_allocations,
    to_date,
    validate_account,
)
from erp_payments.money import to_decimal
from erp_payments.statements import delete_statement_lines

__all__ = [
    "PLAN_ATTR",
    "bank_account_hooks",
    "bank_statement_hooks",
    "bank_statement_line_hooks",
    "payment_entry_hooks",
    "validate_payment_settings",
]

#: Attribute the submit hooks use to hand the plan from before_submit to on_submit.
PLAN_ATTR: Final = "_payments_posting_plan"
#: Set when a draft update states another exchange rate than the stored one.
NEW_RATE_ATTR: Final = "_payments_new_rate"

Hook = Callable[[Any, Any], Awaitable[None]]


def _request_state(ctx: Any, entity: str) -> tuple[Any, UUID, UUID | None]:
    """Connection, tenant and document id from a request hook context."""
    engine = getattr(ctx, "engine", None)
    connection = getattr(getattr(engine, "tx", None), "connection", None)
    if engine is None or connection is None:
        raise errors.IntegrationError(f"{entity} hooks need the request transaction connection")
    try:
        tenant_id = UUID(str(ctx.tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{entity} hooks need a tenant-scoped context") from exc
    raw = getattr(ctx, "document_id", None)
    document_id = UUID(str(raw)) if raw is not None else None
    return engine, tenant_id, document_id


async def _payment_document_id(ctx: Any, doc: Any, tenant_id: UUID, connection: Any) -> UUID:
    """Resolve the payment id on create (the context may not carry it yet)."""
    raw = getattr(ctx, "document_id", None)
    if raw is not None:
        return UUID(str(raw))
    name = doc.get("name") if isinstance(doc, dict) else None
    if not name:
        raise errors.IntegrationError(f"{PAYMENT_ENTRY} hook document has no name")
    found = await connection.fetchval(
        "SELECT id FROM payments.payment_entry WHERE tenant_id = $1 AND name = $2",
        tenant_id,
        str(name),
    )
    if found is None:
        raise errors.IntegrationError(f"{PAYMENT_ENTRY} hook document {name!r} is not stored")
    return UUID(str(found))


async def _base_currency(ctx: Any) -> str | None:
    """The base currency a payment submitted now would post in, if knowable."""
    engine, tenant_id, _ = _request_state(ctx, PAYMENT_ENTRY)
    service = ctx.services.optional(posting.INVOICE_SERVICE)
    if service is None:
        return None
    base = await service.base_currency(
        engine.tx.connection, tenant_id=tenant_id, services=ctx.services, features=ctx.features
    )
    return str(base)


def payment_entry_hooks() -> dict[HookEvent, Hook]:
    """Every lifecycle hook for Payment Entry."""

    async def note_rate_base(ctx: Any, payment_id: UUID, *, new_rate: bool) -> None:
        """Keep the base currency a draft's rate was stated against (#443).

        The submit ignores a rate stated against another one. Saving the
        draft clears it, so that the right rate can be entered even when it
        is the same number.
        """
        engine, tenant_id, _ = _request_state(ctx, PAYMENT_ENTRY)
        base = await _base_currency(ctx)
        if base is None:
            return
        connection = engine.tx.connection
        stated = await connection.fetchval(
            "SELECT base_currency FROM payments.payment_entry WHERE id = $1 AND tenant_id = $2",
            payment_id,
            tenant_id,
        )
        if stated == base:
            return
        values: dict[str, Any] = {"base_currency": base}
        if not new_rate:
            values["exchange_rate"] = None
        await update(connection, ENTRY_TABLE, payment_id, values, tenant_id=tenant_id)

    async def reset_status(doc: Any, ctx: Any) -> None:
        if not isinstance(doc, dict):
            return
        doc["status"] = "Draft"
        doc["unallocated_amount"] = 0
        original = ctx.amended_from
        if original is not None and original.get("base_currency") != await _base_currency(ctx):
            # A rate stated against another base currency is no rate in this
            # one: without it the submit quotes again, or refuses (#436).
            doc["exchange_rate"] = None

    async def guard_status(doc: Any, ctx: Any) -> None:
        """Refuse foreign draft edits and client-driven status changes."""
        if not isinstance(doc, dict):
            return
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        stored = await engine.tx.connection.fetchrow(
            "SELECT status, owner_id, docstatus, exchange_rate FROM payments.payment_entry"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        if stored is None:
            return
        rate = doc.get("exchange_rate")
        if rate is not None and (
            stored["exchange_rate"] is None or to_decimal(rate) != stored["exchange_rate"]
        ):
            setattr(ctx, NEW_RATE_ATTR, True)
        roles = tuple(getattr(engine, "roles", None) or ())
        if int(stored["docstatus"]) == 0 and not (
            {"Tenant Admin", "Payments Manager"} & set(roles)
        ):
            owner = stored["owner_id"]
            owner_id = UUID(str(owner)) if owner is not None else None
            caller = getattr(ctx, "user_id", None)
            caller_id = UUID(str(caller)) if caller is not None else None
            if caller_id is None or caller_id != owner_id:
                raise errors.PermissionDenied(
                    "Only its owner or a Payments Manager may edit this payment draft"
                )
        if doc.get("status") != stored["status"]:
            raise errors.ValidationError(
                f"Invalid {PAYMENT_ENTRY} document: status is server-managed",
                field_errors=[
                    {
                        "field": "status",
                        "message": "status moves only through submit and cancel",
                    }
                ],
            )

    async def after_insert(doc: Any, ctx: Any) -> None:
        engine, tenant_id, _ = _request_state(ctx, PAYMENT_ENTRY)
        connection = engine.tx.connection
        document_id = await _payment_document_id(ctx, doc, tenant_id, connection)
        await note_rate_base(ctx, document_id, new_rate=True)
        await posting.validate_draft_allocation_totals(
            connection, tenant_id=tenant_id, payment_id=document_id
        )
        original = ctx.amended_from
        if original is not None:
            await keep_statement_line(connection, tenant_id, document_id, original)

    async def keep_statement_line(
        connection: Any, tenant_id: UUID, payment_id: UUID, original: Any
    ) -> None:
        """An amendment still pays the original's statement line, and only one may.

        Without that line it is refused: the statement may be there again, read in
        another way, and nobody could tell that its line and this payment are one.
        """
        fingerprint = original.get("statement_line_fingerprint")
        if fingerprint is None:
            return
        # By bank account too, for the unique index. The line may have moved to another.
        line = await connection.fetchrow(
            "SELECT id, payment_entry FROM payments.bank_statement_line"
            " WHERE tenant_id = $1 AND fingerprint = $2 AND deleted_at IS NULL"
            " AND bank_account = ANY(ARRAY(SELECT id FROM payments.bank_account"
            " WHERE tenant_id = $1)) FOR NO KEY UPDATE",
            tenant_id,
            fingerprint,
        )
        if line is None:
            raise errors.ConflictError(
                f"Cannot amend {original['name']}: the statement line it was created from is gone",
                code="payments.error.line_gone",
                params={"payment": str(original["name"])},
            )
        await matching.refuse_second_payment(connection, tenant_id=tenant_id, line_id=line["id"])
        if line["payment_entry"] is not None:
            other = await connection.fetchval(
                "SELECT name FROM payments.payment_entry WHERE tenant_id = $1 AND id = $2",
                tenant_id,
                line["payment_entry"],
            )
            raise errors.ConflictError(
                f"Cannot amend {original['name']}: the statement line it was created from is"
                f" matched with {other}",
                code="payments.error.line_paid",
                params={"payment": str(original["name"]), "other": str(other)},
            )
        await update(
            connection,
            ENTRY_TABLE,
            payment_id,
            {"statement_line": line["id"], "statement_line_fingerprint": fingerprint},
            tenant_id=tenant_id,
        )

    async def after_update(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        if document_id is None:
            raise errors.IntegrationError(f"{PAYMENT_ENTRY} update hook has no document id")
        await note_rate_base(ctx, document_id, new_rate=getattr(ctx, NEW_RATE_ATTR, False))
        await posting.validate_draft_allocation_totals(
            engine.tx.connection, tenant_id=tenant_id, payment_id=document_id
        )

    async def before_submit(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        if document_id is None:
            raise errors.IntegrationError(f"{PAYMENT_ENTRY} submit hook has no document id")
        plan = await posting.prepare_payment(
            engine.tx.connection,
            tenant_id=tenant_id,
            payment_id=document_id,
            features=ctx.features,
            services=ctx.services,
        )
        setattr(ctx, PLAN_ATTR, plan)

    async def on_submit(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        if document_id is None:
            raise errors.IntegrationError(f"{PAYMENT_ENTRY} submit hook has no document id")
        connection = engine.tx.connection
        plan = getattr(ctx, PLAN_ATTR, None)
        if plan is None or plan.payment_id != document_id:
            plan = await posting.prepare_payment(
                connection,
                tenant_id=tenant_id,
                payment_id=document_id,
                features=ctx.features,
                services=ctx.services,
            )
        await posting.post_payment(
            connection, tenant_id=tenant_id, plan=plan, services=ctx.services
        )
        invoice_service = ctx.services.optional(posting.INVOICE_SERVICE)
        if invoice_service is None:  # pragma: no cover - prepare already refused
            raise errors.IntegrationError("invoicing service disappeared during submit")
        for item in plan.allocations:
            await update_where(
                connection,
                ALLOCATION_TABLE,
                {"invoice_base_amount": item.invoice_base_amount},
                {"parent_id": document_id, "invoice": item.invoice_id, "deleted_at": None},
                tenant_id=tenant_id,
            )
        await invoice_service.apply_allocations(
            connection,
            tenant_id=tenant_id,
            allocations=[
                {
                    "invoice_entity": item.invoice_entity,
                    "invoice": item.invoice_id,
                    "amount": item.amount,
                }
                for item in plan.allocations
            ],
        )
        await update(
            connection,
            ENTRY_TABLE,
            document_id,
            {
                "status": "Submitted",
                "base_currency": plan.base_currency,
                "exchange_rate": plan.exchange_rate,
                "unallocated_amount": plan.unallocated_amount,
                "modified_at": NOW,
            },
            tenant_id=tenant_id,
        )

    async def before_cancel(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        if document_id is None:
            raise errors.IntegrationError(f"{PAYMENT_ENTRY} cancel hook has no document id")
        connection = engine.tx.connection
        matched = await connection.fetch(
            "SELECT id FROM payments.bank_statement_line"
            " WHERE tenant_id = $1 AND payment_entry = $2 AND deleted_at IS NULL"
            " ORDER BY id FOR UPDATE",
            tenant_id,
            document_id,
        )
        if matched:
            raise errors.ValidationError(
                f"Cannot cancel {PAYMENT_ENTRY} {document_id}: it is matched to a statement line",
                field_errors=[
                    {
                        "field": "docstatus",
                        "message": "un-match the statement line(s) first",
                    }
                ],
            )
        allocations = allocation_rows(
            await load_allocations(connection, tenant_id=tenant_id, payment_id=document_id)
        )
        invoice_service = ctx.services.optional(posting.INVOICE_SERVICE)
        if invoice_service is None:
            raise errors.ValidationError(
                "Payment cannot be cancelled: the invoicing service is unavailable",
                field_errors=[
                    {"field": "docstatus", "message": "enable the Invoicing module first"}
                ],
            )
        await invoice_service.apply_allocations(
            connection,
            tenant_id=tenant_id,
            allocations=[
                {
                    "invoice_entity": INVOICE_ENTITIES[item.invoice_type],
                    "invoice": item.invoice_id,
                    "amount": item.amount,
                }
                for item in allocations
            ],
            reverse=True,
        )
        await posting.reverse_payment(connection, tenant_id=tenant_id, payment_id=document_id)

    async def on_cancel(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, PAYMENT_ENTRY)
        if document_id is None:
            raise errors.IntegrationError(f"{PAYMENT_ENTRY} cancel hook has no document id")
        await update(
            engine.tx.connection,
            ENTRY_TABLE,
            document_id,
            {"status": "Cancelled", "modified_at": NOW},
            tenant_id=tenant_id,
        )

    for hook in (
        reset_status,
        guard_status,
        after_insert,
        after_update,
        before_submit,
        on_submit,
        before_cancel,
        on_cancel,
    ):
        hook.__name__ = f"{hook.__name__}_payment_entry"
    return {
        "before_insert": reset_status,
        "before_update": guard_status,
        "after_insert": after_insert,
        "after_update": after_update,
        "before_submit": before_submit,
        "on_submit": on_submit,
        "before_cancel": before_cancel,
        "on_cancel": on_cancel,
    }


async def validate_payment_settings(doc: Any, ctx: Any) -> None:
    """Validate the configured advance and exchange accounts early."""
    if not isinstance(doc, dict):
        return
    engine, tenant_id, _ = _request_state(ctx, PAYMENT_SETTINGS)
    if doc.get(ADVANCE_ACCOUNT) is not None:
        await validate_account(
            engine.tx.connection,
            tenant_id=tenant_id,
            account_id=UUID(str(doc[ADVANCE_ACCOUNT])),
            field=ADVANCE_ACCOUNT,
            root_types=("Asset", "Liability"),
            account_types=("none", "bank", "cash"),
            services=engine.services,
        )
    if doc.get(EXCHANGE_GAIN_LOSS_ACCOUNT) is not None:
        await validate_account(
            engine.tx.connection,
            tenant_id=tenant_id,
            account_id=UUID(str(doc[EXCHANGE_GAIN_LOSS_ACCOUNT])),
            field=EXCHANGE_GAIN_LOSS_ACCOUNT,
            root_types=("Income", "Expense"),
            services=engine.services,
        )


async def _refuse_second_default(
    engine: Any, tenant_id: UUID, currency: str, document_id: UUID | None
) -> None:
    """One account per currency stands on invoices; name it to whoever may read it."""
    other = await engine.tx.connection.fetchval(
        "SELECT id FROM payments.bank_account"
        " WHERE tenant_id = $1 AND currency_code = $2 AND id IS DISTINCT FROM $3"
        " AND invoice_default AND active AND deleted_at IS NULL",
        tenant_id,
        currency,
        document_id,
    )
    if other is None:
        return
    try:
        name = (await read_document(engine, BANK_ACCOUNT, other)).get("bank_name")
    except (errors.NotFound, errors.PermissionDenied):
        name = None
    account = str(name or "another account")
    if name:
        code = "payments.error.second_invoice_account"
    else:
        code = "payments.error.hidden_invoice_account"
    message = f"invoices in {currency} already show {account}"
    raise errors.ValidationError(
        f"Invalid {BANK_ACCOUNT} document: {message}",
        field_errors=[{"field": "invoice_default", "code": code, "message": message}],
        code=code,
        params={"currency": currency, "account": account},
    )


def bank_account_hooks() -> dict[HookEvent, Hook]:
    """Normalize and validate a bank account's currency and ledger account."""

    async def validate_bank_account(doc: Any, ctx: Any) -> None:
        if not isinstance(doc, dict):
            return
        if doc.get("currency_code") is None:
            return  # Emptied: the engine names the field after the hooks.
        code = valid_currency_code(doc["currency_code"])
        if code is None:
            raise errors.ValidationError(
                f"Invalid {BANK_ACCOUNT} document: currency is not ISO 4217",
                field_errors=[
                    {
                        "field": "currency_code",
                        "message": "must be three uppercase letters (for example USD)",
                    }
                ],
            )
        doc["currency_code"] = code
        engine, tenant_id, _ = _request_state(ctx, BANK_ACCOUNT)
        await validate_account(
            engine.tx.connection,
            tenant_id=tenant_id,
            account_id=UUID(str(doc["account"])),
            field="account",
            currency=code,
            services=engine.services,
        )
        if doc.get("invoice_default") and doc.get("active"):
            await _refuse_second_default(engine, tenant_id, code, ctx.document_id)

    validate_bank_account.__name__ = "validate_bank_account_bank_account"
    return {"validate": validate_bank_account}


def bank_statement_hooks() -> dict[HookEvent, Hook]:
    """Validate statement dates, normalize its currency, delete its lines with it."""

    async def validate_statement(doc: Any, ctx: Any) -> None:
        del ctx
        if not isinstance(doc, dict):
            return
        if doc.get("currency_code") is None:
            return  # Emptied: the engine names the field after the hooks.
        code = valid_currency_code(doc["currency_code"])
        if code is None:
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT} document: currency is not ISO 4217",
                field_errors=[
                    {
                        "field": "currency_code",
                        "message": "must be three uppercase letters (for example USD)",
                    }
                ],
            )
        doc["currency_code"] = code
        start = doc.get("period_start")
        end = doc.get("period_end")
        if (
            start is not None
            and end is not None
            and to_date(end, field="period_end") < to_date(start, field="period_start")
        ):
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT} document: the period ends before it starts",
                field_errors=[
                    {"field": "period_end", "message": "must be on or after the period start"}
                ],
            )

    async def delete_lines(doc: Any, ctx: Any) -> None:
        del doc
        engine, _, document_id = _request_state(ctx, BANK_STATEMENT)
        if document_id is not None:
            await delete_statement_lines(engine, document_id)

    validate_statement.__name__ = "validate_statement_bank_statement"
    delete_lines.__name__ = "delete_lines_bank_statement"
    return {"validate": validate_statement, "before_delete": delete_lines}


def bank_statement_line_hooks() -> dict[HookEvent, Hook]:
    """Server-manage line status and lock matched lines against edits."""

    async def reset_line(doc: Any, ctx: Any) -> None:
        if not isinstance(doc, dict):
            return
        if doc.get("status") not in (None, "Unmatched"):
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT_LINE} document: status is server-managed",
                field_errors=[{"field": "status", "message": "import or match the line"}],
            )
        doc["status"] = "Unmatched"
        doc["payment_entry"] = None
        doc["matched_amount"] = 0

    async def guard_matched_line(doc: Any, ctx: Any) -> None:
        if not isinstance(doc, dict):
            return
        engine, tenant_id, document_id = _request_state(ctx, BANK_STATEMENT_LINE)
        stored = await engine.tx.connection.fetchrow(
            "SELECT payment_entry, status FROM payments.bank_statement_line"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        if stored is None:
            return
        if stored["payment_entry"] is not None:
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT_LINE} document: a matched line is locked",
                field_errors=[
                    {
                        "field": "payment_entry",
                        "message": "un-match the line before changing it",
                    }
                ],
            )
        if doc.get("status") not in (None, stored["status"]):
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT_LINE} document: status is server-managed",
                field_errors=[{"field": "status", "message": "use the matching action"}],
            )
        if stored["status"] == "Matched":
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT_LINE} document: a matched line is locked",
                field_errors=[{"field": "status", "message": "un-match the line first"}],
            )

    async def block_matched_delete(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, BANK_STATEMENT_LINE)
        # Locked, so a payment that is being made from the line is seen or finds none.
        line = await engine.tx.connection.fetchrow(
            "SELECT payment_entry FROM payments.bank_statement_line"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR UPDATE",
            document_id,
            tenant_id,
        )
        if document_id is None or line is None:
            return
        if line["payment_entry"] is not None:
            raise errors.ValidationError(
                f"Invalid {BANK_STATEMENT_LINE} document: a matched line is locked",
                field_errors=[{"field": "payment_entry", "message": "un-match the line first"}],
            )
        payment = await matching.payment_from_line(
            engine.tx.connection, tenant_id=tenant_id, line_id=document_id
        )
        if payment is not None:
            name = str(payment["name"])
            raise errors.ConflictError(
                f"The statement line cannot be deleted: payment {name} was created from it",
                code="payments.error.line_in_use",
                params={"payment": name},
            )

    reset_line.__name__ = "reset_line_bank_statement_line"
    guard_matched_line.__name__ = "guard_matched_line_bank_statement_line"
    block_matched_delete.__name__ = "block_matched_delete_bank_statement_line"
    return {
        "before_insert": reset_line,
        "validate": guard_matched_line,
        "before_delete": block_matched_delete,
    }
