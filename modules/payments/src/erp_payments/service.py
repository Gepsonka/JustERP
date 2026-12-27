"""The ``payments.invoice_accounts`` service: where customers pay (issue #527).

Invoicing copies the account onto a sales invoice when it is submitted. An
**internal** service: the account is meant for everybody who gets the invoice,
so the rights to bank accounts do not matter here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

import asyncpg

__all__ = ["INVOICE_ACCOUNTS_SERVICE", "InvoiceAccount", "InvoiceAccountsService"]

#: Service (and feature) name invoicing asks the registry for.
INVOICE_ACCOUNTS_SERVICE: Final = "payments.invoice_accounts"


@dataclass(frozen=True, slots=True)
class InvoiceAccount:
    """What an invoice says about a bank account."""

    bank_name: str
    account_number: str | None
    iban: str | None
    bic: str | None


class InvoiceAccountsService:
    """Registry service behind ``payments.invoice_accounts`` (see the module doc)."""

    async def default_account(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, currency: str
    ) -> InvoiceAccount | None:
        """The active account that invoices in ``currency`` show, if one is chosen."""
        row = await connection.fetchrow(
            "SELECT bank_name, account_number, iban, bic FROM payments.bank_account"
            " WHERE tenant_id = $1 AND currency_code = $2"
            " AND invoice_default AND active AND deleted_at IS NULL",
            tenant_id,
            currency,
        )
        return None if row is None else InvoiceAccount(**dict(row))
