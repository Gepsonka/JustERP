"""Payment document helpers: kinds, stored rows and account resolution.

The engine hands hooks only the parent columns on create/update, while
the allocation child rows land after ``before_insert``. These helpers
read the stored rows in the same transaction; the submit path builds
one plan, and a refusal rolls the whole request back.

Sales and purchase invoices are named by ``invoice_type`` in the child
table. The mapping below is the only place the payment module knows
which invoice entity an allocation means; the invoice rows themselves
are read and locked through the ``invoicing.invoices`` service.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_payments.money import to_decimal

__all__ = [
    "ADVANCE_ACCOUNT",
    "BANK_ACCOUNT",
    "BANK_STATEMENT",
    "BANK_STATEMENT_LINE",
    "INVOICE_ENTITIES",
    "INVOICE_LABELS",
    "PAY",
    "PAYMENT_ALLOCATION",
    "PAYMENT_ENTRY",
    "PAYMENT_SETTINGS",
    "RECEIVE",
    "load_allocations",
    "load_payment",
    "load_settings",
    "parse_id",
    "statement_fingerprint",
    "to_date",
    "validate_account",
]

#: Entity keys owned by this module.
PAYMENT_ENTRY: Final = "payments.PaymentEntry"
PAYMENT_ALLOCATION: Final = "payments.PaymentAllocation"
PAYMENT_SETTINGS: Final = "payments.PaymentSettings"
BANK_ACCOUNT: Final = "payments.BankAccount"
BANK_STATEMENT: Final = "payments.BankStatement"
BANK_STATEMENT_LINE: Final = "payments.BankStatementLine"

#: Payment directions (metadata select values).
RECEIVE: Final = "Receive"
PAY: Final = "Pay"

#: Allocation label -> invoice entity, and back.
INVOICE_ENTITIES: Final = {
    "Sales Invoice": "invoicing.SalesInvoice",
    "Purchase Invoice": "invoicing.PurchaseInvoice",
}
INVOICE_LABELS: Final = {entity: label for label, entity in INVOICE_ENTITIES.items()}

#: The result of a payment's unallocated remainder.
ADVANCE_ACCOUNT: Final = "advance_account"


async def load_payment(
    connection: asyncpg.Connection, *, tenant_id: UUID, payment_id: UUID
) -> dict[str, Any]:
    """Load one payment header tenant-scoped."""
    row = await connection.fetchrow(
        "SELECT * FROM payments.payment_entry"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        payment_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {PAYMENT_ENTRY} document {payment_id}")
    return dict(row)


async def load_allocations(
    connection: asyncpg.Connection, *, tenant_id: UUID, payment_id: UUID
) -> list[dict[str, Any]]:
    """Load a payment's allocation rows in display order."""
    rows = await connection.fetch(
        "SELECT * FROM payments.payment_allocation"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'allocations'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        payment_id,
    )
    return [dict(row) for row in rows]


async def load_settings(
    connection: asyncpg.Connection, *, tenant_id: UUID
) -> dict[str, UUID | None]:
    """The tenant's payment settings; every account is optional."""
    row = await connection.fetchrow(
        "SELECT advance_account FROM payments.payment_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    if row is None:
        return {ADVANCE_ACCOUNT: None}
    return {
        ADVANCE_ACCOUNT: (
            UUID(str(row[ADVANCE_ACCOUNT])) if row[ADVANCE_ACCOUNT] is not None else None
        )
    }


async def validate_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    field: str,
    currency: str | None = None,
) -> str | None:
    """Validate one live, enabled, leaf account; return its currency.

    ``currency`` is checked when the account declares one, so a payment
    never posts into a differently denominated account. The posting
    service re-checks the same rule; this runs first for a field-level
    error naming the payment setting.
    """
    row = await connection.fetchrow(
        "SELECT is_group, disabled, currency FROM accounting.account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        account_id,
        tenant_id,
    )
    if row is None:
        raise errors.ValidationError(
            f"Invalid payment: {field} is unknown in this tenant",
            field_errors=[{"field": field, "message": "account is unknown or deleted"}],
        )
    if bool(row["is_group"]):
        raise errors.ValidationError(
            f"Invalid payment: {field} is a group account",
            field_errors=[{"field": field, "message": "postings live on leaf accounts"}],
        )
    if bool(row["disabled"]):
        raise errors.ValidationError(
            f"Invalid payment: {field} is disabled",
            field_errors=[{"field": field, "message": "enable the account first"}],
        )
    account_currency = str(row["currency"]).strip().upper() if row["currency"] else None
    if currency is not None and account_currency is not None and account_currency != currency:
        raise errors.ValidationError(
            f"Invalid payment: {field} is kept in {account_currency},"
            f" but the payment is in {currency}",
            field_errors=[
                {
                    "field": field,
                    "message": f"must be kept in {currency} or in no specific currency",
                }
            ],
        )
    return account_currency


def parse_id(value: object, *, field: str) -> UUID | None:
    """Parse an optional UUID text column (400 when malformed)."""
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {field} {value!r}",
            field_errors=[{"field": field, "message": "is not a valid id"}],
        ) from exc


def to_date(value: object, *, field: str = "posting_date") -> date:
    """Coerce a stored date column (or its ISO text) to :class:`date`."""
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid {field}",
            field_errors=[{"field": field, "message": "is not a valid date"}],
        ) from exc


@dataclass(frozen=True, slots=True)
class AllocationRow:
    """One allocation as stored on a draft payment."""

    invoice_type: str
    invoice_id: UUID
    invoice_name: str | None
    amount: Decimal


def allocation_rows(rows: list[dict[str, Any]]) -> list[AllocationRow]:
    """Normalize stored child rows, refusing malformed or non-positive rows."""
    result: list[AllocationRow] = []
    for index, row in enumerate(rows):
        label = str(row.get("invoice_type") or "")
        if label not in INVOICE_ENTITIES:
            raise errors.ValidationError(
                f"Invalid allocation lines[{index}]: unknown invoice type",
                field_errors=[
                    {"field": f"lines[{index}].invoice_type", "message": "choose an invoice type"}
                ],
            )
        try:
            invoice_id = UUID(str(row.get("invoice")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid allocation lines[{index}]: invoice is not a valid id",
                field_errors=[{"field": f"lines[{index}].invoice", "message": "not a valid id"}],
            ) from exc
        try:
            amount = to_decimal(row.get("allocated_amount"))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid allocation lines[{index}]: amount is not numeric",
                field_errors=[
                    {"field": f"lines[{index}].allocated_amount", "message": "must be numeric"}
                ],
            ) from exc
        if amount <= 0:
            raise errors.ValidationError(
                f"Invalid allocation lines[{index}]: amount must be greater than zero",
                field_errors=[
                    {
                        "field": f"lines[{index}].allocated_amount",
                        "message": "must be greater than zero",
                    }
                ],
            )
        result.append(
            AllocationRow(
                invoice_type=label,
                invoice_id=invoice_id,
                invoice_name=(str(row["invoice_name"]) if row.get("invoice_name") else None),
                amount=amount,
            )
        )
    return result


def statement_fingerprint(
    *,
    bank_account: UUID,
    statement: UUID,
    line_date: date,
    description: str,
    amount: Decimal,
    reference: str | None,
    occurrence: int = 0,
) -> str:
    """Stable hash of one statement row for idempotent imports.

    The canonical fields are normalised (trimmed text, integer/quantized
    amount) and a per-file occurrence counter keeps genuinely identical
    transactions distinct while a re-import of the same file reproduces
    the same hashes.
    """
    import hashlib

    payload = "|".join(
        (
            str(bank_account),
            str(statement),
            line_date.isoformat(),
            " ".join(description.split()),
            format(amount, "f"),
            " ".join((reference or "").split()),
            str(occurrence),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
