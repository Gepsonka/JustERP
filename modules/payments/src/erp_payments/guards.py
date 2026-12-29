"""Payments table guards as write hooks (issue #359, epic #364).

Two rules the database triggers used to hold now run as payments-owned
after-write hooks, in the writer's transaction, for tenants with the
module enabled; a refusal undoes the write (the write layer runs hooked
writes in a savepoint):

- :func:`check_payment_allocation`: an allocation names a live payment and
  a live, submitted invoice in the payment's currency, and neither the
  payment amount nor the invoice outstanding amount is exceeded by the
  payment's allocations. It locks the payments ``FOR NO KEY UPDATE`` (an
  allocation's foreign key already holds ``KEY SHARE``) in id order before
  summing their allocations, so two transactions allocating from one payment
  queue and the second sees the first's rows. Invoices are read
  (and locked) through the ``invoicing.invoices`` service, never by table.
- :func:`lock_matched_statement_line`: a matched bank statement line cannot
  be deleted or edited, except clearing its payment link (un-matching).
  The write layer reads the affected lines ``FOR UPDATE`` before the write.

Both refuse with the ``[user-facing]`` sentence the triggers raised, in
the shape the resource API gave it (a 400 on ``body`` naming the entity).

Two before-write hooks set what is read-only, so that no document hook may:
:func:`stamp_statement_import` the import time of a new bank statement, and
:func:`identify_statement_line` the fingerprint of a line entered by hand. An
import brings the fingerprints of its lines along.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.sdk import NOW, WriteEvent, WriteHook, write_hooks
from erp_core.services import get_service_registry

from erp_payments.documents import (
    BANK_STATEMENT_LINE,
    INVOICE_SERVICE,
    PAYMENT_ALLOCATION,
    PURCHASE_INVOICE,
    SALES_INVOICE,
    statement_fingerprint,
    to_date,
)

__all__ = [
    "check_payment_allocation",
    "identify_statement_line",
    "lock_matched_statement_line",
    "register_write_hooks",
    "stamp_statement_import",
]

logger = logging.getLogger(__name__)

MODULE: Final = "payments"
ALLOCATION_TABLE: Final = "payments.payment_allocation"
STATEMENT_LINE_TABLE: Final = "payments.bank_statement_line"
STATEMENT_TABLE: Final = "payments.bank_statement"

#: Columns un-matching may change on a matched statement line.
_UNMATCH_COLUMNS: Final = frozenset(
    {"payment_entry", "status", "matched_amount", "modified_at", "modified_by", "version"}
)


def _refused(entity_key: str, reason: str) -> errors.ValidationError:
    """The 400 the resource API gave a ``[user-facing]`` trigger refusal."""
    logger.warning("Data violation on %s (write hook): %s", entity_key, reason)
    return errors.ValidationError(
        f"Invalid {entity_key} values: {reason}",
        field_errors=[{"field": "body", "message": reason}],
        params={"entity": entity_key},
    )


def _allocation_refused(reason: str) -> errors.ValidationError:
    return _refused(PAYMENT_ALLOCATION, f"Payment allocation {reason}")


def _amount(value: Any) -> Decimal:
    return Decimal(str(value)) if value is not None else Decimal(0)


async def check_payment_allocation(event: WriteEvent) -> None:
    """Allocations stay within their payment and their invoices' outstanding amounts."""
    if event.op == "delete":
        return
    rows = [change.new for change in event.changes if change.new is not None]
    if not rows:
        return
    payment_ids = sorted({UUID(str(row["parent_id"])) for row in rows})
    payments = await event.connection.fetch(
        "SELECT id, amount, upper(currency_code) AS currency_code FROM payments.payment_entry"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL"
        " ORDER BY id FOR NO KEY UPDATE",
        event.tenant_id,
        payment_ids,
    )
    by_id = {UUID(str(row["id"])): row for row in payments}
    totals = await _allocated(event, payment_ids)
    for row in rows:
        payment = by_id.get(UUID(str(row["parent_id"])))
        if payment is None:
            raise _allocation_refused("names an unknown payment")
        if _others(totals, row, invoice=False) + _amount(row["allocated_amount"]) > _amount(
            payment["amount"]
        ):
            raise _allocation_refused("exceeds the payment amount")
    invoices = await _invoices(event, rows)
    for row in rows:
        invoice = invoices[_invoice_key(row)]
        if int(invoice["docstatus"]) != 1:
            raise _allocation_refused("names an invoice that is not submitted")
        payment = by_id[UUID(str(row["parent_id"]))]
        if str(invoice["currency_code"]).upper() != payment["currency_code"]:
            raise _allocation_refused("names an invoice in another currency")
        if _others(totals, row, invoice=True) + _amount(row["allocated_amount"]) > _amount(
            invoice["outstanding_amount"]
        ):
            raise _allocation_refused("exceeds the invoice outstanding amount")


type _Totals = dict[tuple[Any, ...], Decimal]


async def _allocated(event: WriteEvent, payment_ids: Sequence[UUID]) -> _Totals:
    """Live allocated sums per (payment, field) and per (payment, field, invoice).

    The batch's own rows are stored already (after hook), so each row's
    "other allocations" are these sums minus the row itself when it is live.
    """
    sums = await event.connection.fetch(
        "SELECT parent_id, parent_field, invoice, sum(allocated_amount) AS total"
        " FROM payments.payment_allocation"
        " WHERE tenant_id = $1 AND parent_id = ANY($2::uuid[]) AND deleted_at IS NULL"
        " GROUP BY parent_id, parent_field, invoice",
        event.tenant_id,
        list(payment_ids),
    )
    totals: _Totals = {}
    for row in sums:
        parent = (UUID(str(row["parent_id"])), row["parent_field"])
        total = _amount(row["total"])
        totals[parent] = totals.get(parent, Decimal(0)) + total
        totals[(*parent, UUID(str(row["invoice"])))] = total
    return totals


def _others(totals: _Totals, row: dict[str, Any], *, invoice: bool) -> Decimal:
    """Live allocations sharing ``row``'s payment (and invoice), without ``row``."""
    key: tuple[Any, ...] = (UUID(str(row["parent_id"])), row["parent_field"])
    if invoice:
        key = (*key, UUID(str(row["invoice"])))
    total = totals.get(key, Decimal(0))
    if row.get("deleted_at") is None:
        total -= _amount(row["allocated_amount"])
    return total


def _invoice_key(row: dict[str, Any]) -> tuple[str, UUID]:
    entity = SALES_INVOICE if row["invoice_type"] == "Sales Invoice" else PURCHASE_INVOICE
    return entity, UUID(str(row["invoice"]))


async def _invoices(
    event: WriteEvent, rows: Sequence[dict[str, Any]]
) -> dict[tuple[str, UUID], dict[str, Any]]:
    """Lock and load the rows' invoices through the invoicing service."""
    service = get_service_registry().optional(INVOICE_SERVICE)
    if service is None:
        raise errors.IntegrationError(
            f"{PAYMENT_ALLOCATION} checks need the {INVOICE_SERVICE} service"
        )
    try:
        loaded: dict[tuple[str, UUID], dict[str, Any]] = await service.lock_invoices(
            event.connection,
            tenant_id=event.tenant_id,
            invoices=sorted({_invoice_key(row) for row in rows}),
        )
    except errors.NotFound as exc:
        raise _allocation_refused("names an unknown invoice") from exc
    return loaded


async def lock_matched_statement_line(event: WriteEvent) -> None:
    """Matched statement lines are locked: only un-matching may touch them."""
    for change in event.changes:
        old, new = change.old, change.new
        if old is None or old.get("payment_entry") is None:
            continue
        if new is None or new.get("payment_entry") is not None:
            raise _refused(BANK_STATEMENT_LINE, "Matched bank statement lines are locked")
        changed = {
            column
            for column in old.keys() | new.keys()
            if column not in _UNMATCH_COLUMNS and old.get(column) != new.get(column)
        }
        if changed:
            raise _refused(
                BANK_STATEMENT_LINE, "Only the payment link can change while un-matching"
            )


async def stamp_statement_import(event: WriteEvent) -> None:
    """A new statement was imported now, whoever writes it."""
    for change in event.changes:
        if change.old is None and change.new is not None:
            change.new["imported_at"] = NOW


async def identify_statement_line(event: WriteEvent) -> None:
    """A line entered by hand gets the fingerprint that a file with it would give."""
    for change in event.changes:
        line = change.new
        if change.old is not None or line is None or line.get("fingerprint") is not None:
            continue
        reference = line.get("reference")
        line["fingerprint"] = statement_fingerprint(
            bank_account=UUID(str(line["bank_account"])),
            line_date=to_date(line["line_date"], field="line_date"),
            description=str(line["description"]),
            amount=_amount(line["amount"]),
            reference=str(reference) if reference else None,
        )


#: (table, moment, hook).
_HOOKS: Final[tuple[tuple[str, Literal["before", "after"], WriteHook], ...]] = (
    (ALLOCATION_TABLE, "after", check_payment_allocation),
    (STATEMENT_LINE_TABLE, "before", identify_statement_line),
    (STATEMENT_LINE_TABLE, "after", lock_matched_statement_line),
    (STATEMENT_TABLE, "before", stamp_statement_import),
)


def register_write_hooks() -> None:
    """Register the guards as payments-owned write hooks (idempotent)."""
    for table, when, hook in _HOOKS:
        known = write_hooks.registrations(table, when)
        if not any(registration.hook is hook for registration in known):
            write_hooks.register(table, hook, when=when, module=MODULE)
