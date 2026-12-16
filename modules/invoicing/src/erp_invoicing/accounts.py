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
ledger service runs (which re-checks exactly the same rules). Accounts
are read through the ``accounting.accounts`` service, never from the
chart's tables, and all configured accounts are read in one call.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.services import get_service_registry

from erp_invoicing.documents import INVOICE_SETTINGS

__all__ = [
    "INVOICE_SETTINGS",
    "PurchaseAccounts",
    "SalesAccounts",
    "accounts_service",
    "check_account",
    "resolve_purchase_accounts",
    "resolve_sales_accounts",
    "resolve_tax_account",
    "settings_accounts",
    "validate_configured_account",
]

#: Accounting's chart lookups (hard dependency, internal service).
ACCOUNTS_SERVICE: Final = "accounting.accounts"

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


def accounts_service(services: Any = None) -> Any:
    """The ``accounting.accounts`` service (Accounting is a hard dependency).

    ``services`` is the caller's registry (``ctx.services``); without one
    the process registry the API and the worker build at startup answers.

    :raises errors.IntegrationError: When the registry has no provider,
        which means the module set was assembled without Accounting.
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(ACCOUNTS_SERVICE)
    if service is None:
        raise errors.IntegrationError(
            f"Invoicing needs the {ACCOUNTS_SERVICE} service; is Accounting installed?"
        )
    return service


def check_account(info: Any, *, field: str, currency: str | None = None) -> None:
    """Refuse a missing, group, disabled or differently denominated account."""
    if info is None:
        raise errors.ValidationError(
            f"Invalid invoice: {field} is unknown in this tenant",
            field_errors=[{"field": field, "message": "account is unknown or deleted"}],
        )
    if info.is_group:
        raise errors.ValidationError(
            f"Invalid invoice: {field} is a group account",
            field_errors=[{"field": field, "message": "postings live on leaf accounts"}],
        )
    if info.disabled:
        raise errors.ValidationError(
            f"Invalid invoice: {field} is disabled",
            field_errors=[{"field": field, "message": "enable the account first"}],
        )
    account_currency = info.currency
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


async def validate_configured_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    field: str,
    currency: str | None = None,
    services: Any = None,
) -> UUID:
    """Validate one account is a live, enabled leaf and matches ``currency``.

    ``currency`` is the invoice currency for the party account (the only
    leg that carries a transaction currency): an account declared in
    another currency would be refused by the ledger, so it is refused
    here first with a message naming the setting.
    """
    found = await accounts_service(services).accounts(
        connection, tenant_id=tenant_id, ids=[account_id]
    )
    check_account(found.get(account_id), field=field, currency=currency)
    return account_id


async def _fallback(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    setting: str,
    account_type: str | None = None,
    root_type: str | None = None,
    currency: str | None = None,
    services: Any = None,
) -> UUID:
    """First live, enabled leaf of the chart matching the role, or a clear 400.

    With ``currency`` set (the party account), only an account kept in
    that currency or in no specific currency is a candidate, so a
    multi-currency tenant with one receivable per currency still gets the
    right fallback. A chart with no matching account is a 400 naming the
    setting instead of a ledger rejection.
    """
    account_id = await accounts_service(services).first_leaf(
        connection,
        tenant_id=tenant_id,
        account_type=account_type,
        root_type=root_type,
        currency=currency,
    )
    if account_id is None:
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
    return UUID(str(account_id))


async def _configured_infos(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    configured: Mapping[str, UUID | None],
    services: Any = None,
) -> dict[UUID, Any]:
    """Every configured account of the settings row, read in one service call."""
    ids = [account_id for account_id in configured.values() if account_id is not None]
    found: dict[UUID, Any] = await accounts_service(services).accounts(
        connection, tenant_id=tenant_id, ids=ids
    )
    return found


async def _resolve(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    configured: UUID | None,
    known: Mapping[UUID, Any],
    setting: str,
    account_type: str | None = None,
    root_type: str | None = None,
    currency: str | None = None,
    services: Any = None,
) -> UUID:
    """The configured account (checked against ``known``), else the chart fallback."""
    if configured is not None:
        check_account(known.get(configured), field=setting, currency=currency)
        return configured
    return await _fallback(
        connection,
        tenant_id=tenant_id,
        setting=setting,
        account_type=account_type,
        root_type=root_type,
        currency=currency,
        services=services,
    )


async def resolve_sales_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    need_tax: bool,
    currency: str,
    services: Any = None,
) -> SalesAccounts:
    """Sales invoice accounts: receivable, income and (when taxed) tax payable.

    The receivable must be kept in the invoice currency (or in none), so
    a foreign invoice never posts into a differently denominated party
    account.
    """
    configured = await settings_accounts(connection, tenant_id=tenant_id)
    known = await _configured_infos(
        connection, tenant_id=tenant_id, configured=configured, services=services
    )
    receivable = await _resolve(
        connection,
        tenant_id=tenant_id,
        known=known,
        services=services,
        configured=configured["receivable_account"],
        setting="receivable_account",
        account_type="receivable",
        currency=currency,
    )
    income = await _resolve(
        connection,
        tenant_id=tenant_id,
        known=known,
        services=services,
        configured=configured["income_account"],
        setting="income_account",
        root_type="Income",
    )
    tax: UUID | None = None
    if need_tax:
        tax = await _resolve(
            connection,
            tenant_id=tenant_id,
            known=known,
            services=services,
            configured=configured["tax_payable_account"],
            setting="tax_payable_account",
            account_type="tax",
            root_type="Liability",
        )
    return SalesAccounts(receivable=receivable, income=income, tax=tax)


async def resolve_purchase_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    need_tax: bool,
    currency: str,
    services: Any = None,
) -> PurchaseAccounts:
    """Purchase invoice accounts: payable, expense and (when taxed) tax receivable.

    The payable follows the same currency rule as the receivable.
    """
    configured = await settings_accounts(connection, tenant_id=tenant_id)
    known = await _configured_infos(
        connection, tenant_id=tenant_id, configured=configured, services=services
    )
    payable = await _resolve(
        connection,
        tenant_id=tenant_id,
        known=known,
        services=services,
        configured=configured["payable_account"],
        setting="payable_account",
        account_type="payable",
        currency=currency,
    )
    expense = await _resolve(
        connection,
        tenant_id=tenant_id,
        known=known,
        services=services,
        configured=configured["expense_account"],
        setting="expense_account",
        root_type="Expense",
    )
    tax: UUID | None = None
    if need_tax:
        tax = await _resolve(
            connection,
            tenant_id=tenant_id,
            known=known,
            services=services,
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
    services: Any = None,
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
            connection, tenant_id=tenant_id, account_id=configured, field=field, services=services
        )
    try:
        return await _fallback(
            connection,
            tenant_id=tenant_id,
            setting=setting,
            account_type="tax",
            root_type=root_type,
            services=services,
        )
    except errors.ValidationError:
        return None
