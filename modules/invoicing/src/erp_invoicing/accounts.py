"""Invoice posting-account resolution (issue #60).

Every invoice needs an account for each side of its voucher. The tenant
configures defaults in the ``invoicing.InvoiceSettings`` singleton; when
a default is empty the resolver falls back to the seeded chart by
``account_type`` (receivable, payable, tax) or ``root_type`` (income,
expense). A missing account is refused at submit with a clear error
naming the setting and the fallback — an invoice never posts to a
guessed account.

``accounting.Account`` is a hard dependency of this module, so the links
below always exist; the resolver still validates that a configured
account is a live, enabled leaf, keeping the error readable before the
ledger service runs (which re-checks exactly the same rules).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_invoicing.documents import INVOICE_SETTINGS

__all__ = [
    "INVOICE_SETTINGS",
    "PurchaseAccounts",
    "SalesAccounts",
    "resolve_purchase_accounts",
    "resolve_sales_accounts",
    "resolve_tax_account",
    "settings_accounts",
    "validate_configured_account",
]

#: The settings column names the resolver reads.
_SETTINGS_COLUMNS = (
    "receivable_account",
    "income_account",
    "tax_payable_account",
    "payable_account",
    "expense_account",
    "tax_receivable_account",
)


@dataclass(frozen=True, slots=True)
class SalesAccounts:
    """Resolved accounts for one sales invoice voucher."""

    receivable: UUID
    income: UUID
    tax: UUID | None


@dataclass(frozen=True, slots=True)
class PurchaseAccounts:
    """Resolved accounts for one purchase invoice voucher."""

    payable: UUID
    expense: UUID
    tax: UUID | None


async def settings_accounts(
    connection: asyncpg.Connection, *, tenant_id: UUID
) -> dict[str, UUID | None]:
    """The tenant's configured account ids (``None`` when absent/empty)."""
    row = await connection.fetchrow(
        "SELECT " + ", ".join(_SETTINGS_COLUMNS) + " FROM invoicing.invoice_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    if row is None:
        return dict.fromkeys(_SETTINGS_COLUMNS)
    return {
        column: (UUID(str(row[column])) if row[column] is not None else None)
        for column in _SETTINGS_COLUMNS
    }


async def validate_configured_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    field: str,
    currency: str | None = None,
) -> UUID:
    """Validate one account is a live, enabled leaf and matches ``currency``.

    ``currency`` is the invoice currency for the party account (the only
    leg that carries a transaction currency): an account declared in
    another currency would be refused by the ledger, so it is refused
    here first with a message naming the setting.
    """
    row = await connection.fetchrow(
        "SELECT is_group, disabled, currency FROM accounting.account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        account_id,
        tenant_id,
    )
    if row is None:
        raise errors.ValidationError(
            f"Invalid invoice: {field} is unknown in this tenant",
            field_errors=[{"field": field, "message": "account is unknown or deleted"}],
        )
    if bool(row["is_group"]):
        raise errors.ValidationError(
            f"Invalid invoice: {field} is a group account",
            field_errors=[{"field": field, "message": "postings live on leaf accounts"}],
        )
    if bool(row["disabled"]):
        raise errors.ValidationError(
            f"Invalid invoice: {field} is disabled",
            field_errors=[{"field": field, "message": "enable the account first"}],
        )
    account_currency = str(row["currency"]).strip().upper() if row["currency"] else None
    if currency is not None and account_currency is not None and account_currency != currency:
        raise errors.ValidationError(
            f"Invalid invoice: {field} is kept in {account_currency},"
            f" but the invoice is in {currency}",
            field_errors=[
                {
                    "field": field,
                    "message": f"must be kept in {currency} or in no specific currency",
                }
            ],
        )
    return account_id


async def _fallback(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    setting: str,
    account_type: str | None = None,
    root_type: str | None = None,
    currency: str | None = None,
) -> UUID:
    """First live, enabled leaf of the chart matching the role, or a clear 400.

    With ``currency`` set (the party account), only an account kept in
    that currency or in no specific currency is a candidate, so a
    multi-currency tenant with one receivable per currency still gets the
    right fallback. A chart with no matching account is a 400 naming the
    setting instead of a ledger rejection.
    """
    clauses = ["tenant_id = $1", "deleted_at IS NULL", "not is_group", "not disabled"]
    params: list[object] = [tenant_id]
    if account_type is not None:
        params.append(account_type)
        clauses.append(f"account_type = ${len(params)}")
    if root_type is not None:
        params.append(root_type)
        clauses.append(f"root_type = ${len(params)}")
    if currency is not None:
        params.append(currency)
        clauses.append(f"(currency is null or upper(currency) = upper(${len(params)}))")
    row = await connection.fetchrow(
        "SELECT id FROM accounting.account WHERE "
        + " AND ".join(clauses)
        + " ORDER BY account_code, id LIMIT 1",
        *params,
    )
    if row is None:
        role = account_type or root_type or "posting"
        suffix = f" in {currency}" if currency is not None else ""
        raise errors.ValidationError(
            f"Invoice cannot be submitted: no {role} account is configured{suffix}",
            field_errors=[
                {
                    "field": setting,
                    "message": (
                        f"choose {setting.replace('_', ' ')} in Invoice Settings"
                        f" or add a {role} account{suffix} to the chart"
                    ),
                }
            ],
        )
    return UUID(str(row["id"]))


async def _resolve(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    configured: UUID | None,
    setting: str,
    account_type: str | None = None,
    root_type: str | None = None,
    currency: str | None = None,
) -> UUID:
    """The configured account, else the chart fallback (400 when neither exists)."""
    if configured is not None:
        return await validate_configured_account(
            connection,
            tenant_id=tenant_id,
            account_id=configured,
            field=setting,
            currency=currency,
        )
    return await _fallback(
        connection,
        tenant_id=tenant_id,
        setting=setting,
        account_type=account_type,
        root_type=root_type,
        currency=currency,
    )


async def resolve_sales_accounts(
    connection: asyncpg.Connection, *, tenant_id: UUID, need_tax: bool, currency: str
) -> SalesAccounts:
    """Sales invoice accounts: receivable, income and (when taxed) tax payable.

    The receivable must be kept in the invoice currency (or in none), so
    a foreign invoice never posts into a differently denominated party
    account.
    """
    configured = await settings_accounts(connection, tenant_id=tenant_id)
    receivable = await _resolve(
        connection,
        tenant_id=tenant_id,
        configured=configured["receivable_account"],
        setting="receivable_account",
        account_type="receivable",
        currency=currency,
    )
    income = await _resolve(
        connection,
        tenant_id=tenant_id,
        configured=configured["income_account"],
        setting="income_account",
        root_type="Income",
    )
    tax: UUID | None = None
    if need_tax:
        tax = await _resolve(
            connection,
            tenant_id=tenant_id,
            configured=configured["tax_payable_account"],
            setting="tax_payable_account",
            account_type="tax",
            root_type="Liability",
        )
    return SalesAccounts(receivable=receivable, income=income, tax=tax)


async def resolve_purchase_accounts(
    connection: asyncpg.Connection, *, tenant_id: UUID, need_tax: bool, currency: str
) -> PurchaseAccounts:
    """Purchase invoice accounts: payable, expense and (when taxed) tax receivable.

    The payable follows the same currency rule as the receivable.
    """
    configured = await settings_accounts(connection, tenant_id=tenant_id)
    payable = await _resolve(
        connection,
        tenant_id=tenant_id,
        configured=configured["payable_account"],
        setting="payable_account",
        account_type="payable",
        currency=currency,
    )
    expense = await _resolve(
        connection,
        tenant_id=tenant_id,
        configured=configured["expense_account"],
        setting="expense_account",
        root_type="Expense",
    )
    tax: UUID | None = None
    if need_tax:
        tax = await _resolve(
            connection,
            tenant_id=tenant_id,
            configured=configured["tax_receivable_account"],
            setting="tax_receivable_account",
            account_type="tax",
            root_type="Asset",
        )
    return PurchaseAccounts(payable=payable, expense=expense, tax=tax)


async def resolve_tax_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    role: str,
    configured: UUID | None = None,
    field: str = "tax_account",
) -> UUID | None:
    """Resolve one VAT account role, or ``None`` when the chart has none.

    ``output`` is the sales-side VAT payable (Liability), ``input`` the
    purchase-side VAT receivable (Asset). A configured account (from the
    country pack or Invoice Settings) is validated; the fallback is the
    first seeded tax leaf of the matching root type. A missing fallback is
    left for the submit path to refuse with the field named, so a draft
    with no chart yet can still be created.
    """
    setting = "tax_payable_account" if role == "output" else "tax_receivable_account"
    root_type = "Liability" if role == "output" else "Asset"
    if configured is not None:
        return await validate_configured_account(
            connection, tenant_id=tenant_id, account_id=configured, field=field
        )
    try:
        return await _fallback(
            connection,
            tenant_id=tenant_id,
            setting=setting,
            account_type="tax",
            root_type=root_type,
        )
    except errors.ValidationError:
        return None
