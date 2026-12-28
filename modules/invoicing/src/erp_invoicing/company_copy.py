"""Our own details on an invoice, as they were when it was submitted (issue #527).

The submit writes them, in the transaction that posts. Clients cannot (the
fields are read-only), and the document is frozen from then on: neither a new
address of the company nor another default account changes an old invoice. An
amendment is a new draft and gets what holds when it is submitted.

The company is the seller on a sales invoice and the buyer on a purchase
invoice. Only a sales invoice says where to pay. A tenant without a company gets its
own name as the company's: no invoice goes out without saying from whom.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.countries import COMPANY_DETAIL_LIMITS, company_details

from erp_invoicing.kinds import InvoiceKind

__all__ = ["BANK_ACCOUNT_FEATURE", "BANK_COLUMNS", "COMPANY_COLUMNS", "company_copy"]

#: Feature and service of the bank accounts for invoices (``payments``).
BANK_ACCOUNT_FEATURE: Final = "payments.invoice_accounts"

COMPANY_COLUMNS: Final = (
    "company_id",
    "company_name",
    "company_country",
    *(f"company_{name}" for name in COMPANY_DETAIL_LIMITS),
)
BANK_COLUMNS: Final = (
    "company_bank_name",
    "company_bank_account_number",
    "company_bank_iban",
    "company_bank_bic",
)


async def company_copy(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    currency: str,
    features: Any,
    services: Any,
) -> dict[str, Any]:
    """The columns that hold our company and, on a sales invoice, its bank account."""
    company = await company_details(connection, tenant_id=tenant_id)
    values: dict[str, Any]
    if company is None:
        name = await connection.fetchval("SELECT name FROM core.tenant WHERE id = $1", tenant_id)
        values = {"company_name": name}
    else:
        values = {
            "company_id": company["id"],
            "company_name": company["company_name"],
            "company_country": company["country"],
            **{f"company_{name}": company[name] for name in COMPANY_DETAIL_LIMITS},
        }
    if not kind.receivable or not await features.available(BANK_ACCOUNT_FEATURE):
        return values
    service = services.optional(BANK_ACCOUNT_FEATURE) if services is not None else None
    account = (
        await service.default_account(connection, tenant_id=tenant_id, currency=currency)
        if service is not None
        else None
    )
    if account is not None:
        values |= {
            "company_bank_name": account.bank_name,
            "company_bank_account_number": account.account_number,
            "company_bank_iban": account.iban,
            "company_bank_bic": account.bic,
        }
    return values
