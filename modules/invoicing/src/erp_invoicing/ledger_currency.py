"""The base currency is fixed once the ledger has entries (issue #443).

The ledger's amounts are stated in the base currency and carry no mark of
their own, so a change would mix two currencies in one set of books. Two
rules keep that from happening, both on the Invoice Settings row:

- **A posting fixes it.** :func:`book_base_currency` locks the row and
  writes the currency in force into it, so a later change of the company
  country or of a country pack no longer moves it. Every submit that
  computes base amounts calls it before reading the currency, and a write
  hook calls it for any other ledger entry.
- **A write that changes it is refused** once the ledger has entries
  (:func:`guard_base_currency`). It is a write hook, so it covers every
  writer: the API, the web form, configuration files, module code and MCP.

The row lock orders the two: postings share it, a change takes it alone, so
one of them always sees what the other did.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import (
    NOW,
    FeaturesView,
    ServiceRegistry,
    Table,
    WriteEvent,
    errors,
    update,
    upsert,
    write_hooks,
)
from erp_core.services import get_service_registry

from erp_invoicing.currency import base_currency, fallback_base_currency, valid_currency_code

__all__ = [
    "SETTINGS_TABLE_NAME",
    "book_base_currency",
    "guard_base_currency",
    "register_write_hooks",
    "stored_features",
]

SETTINGS_TABLE_NAME: Final = "invoicing.invoice_settings"
_SETTINGS: Final = Table(
    SETTINGS_TABLE_NAME, columns=("name", "base_currency", "deleted_at", "modified_at", "version")
)
#: The singleton's name, as the settings API creates it.
_SETTINGS_NAME: Final = "invoicing.InvoiceSettings"
#: The service of the module that owns the ledger.
_POSTING_SERVICE: Final = "accounting.posting"

_SELECT: Final = (
    "SELECT id, base_currency, deleted_at FROM invoicing.invoice_settings WHERE tenant_id = $1"
)


def _stored(row: Mapping[str, Any] | None) -> str:
    """The currency a settings row states; empty for no row and no choice."""
    if row is None or row.get("deleted_at") is not None:
        return ""
    return valid_currency_code(row.get("base_currency")) or ""


async def stored_features(connection: Any, *, tenant_id: UUID) -> FeaturesView:
    """The tenant's features as this transaction stores them.

    Write and install hooks get no request context, and the per-process
    cache does not yet know a module enabled in this transaction.
    """
    rows = await connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    return FeaturesView(tenant_id=str(tenant_id), enabled={str(row["module"]) for row in rows})


async def _ensure_row(connection: Any, *, tenant_id: UUID) -> None:
    """Create the singleton without a choice, unless it exists.

    A concurrent first writer makes this wait until it has committed.
    """
    await upsert(
        connection,
        _SETTINGS,
        {"name": _SETTINGS_NAME, "base_currency": ""},
        conflict=None,
        tenant_id=tenant_id,
    )


async def book_base_currency(
    connection: Any,
    *,
    tenant_id: UUID,
    services: ServiceRegistry | None,
    features: Any,
) -> str:
    """The base currency to post in, held until the transaction ends.

    Call it before anything computes a base amount. The first posting
    stores the currency in force, so nothing else can move it afterwards.
    """
    seen = _stored(await connection.fetchrow(_SELECT, tenant_id))
    if seen and (code := _stored(await connection.fetchrow(f"{_SELECT} FOR SHARE", tenant_id))):
        return code
    await _ensure_row(connection, tenant_id=tenant_id)
    # No shared lock first: two first postings upgrading it would deadlock.
    row = await connection.fetchrow(f"{_SELECT} FOR NO KEY UPDATE", tenant_id)
    if code := _stored(row):
        return code
    code = await base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    await update(
        connection,
        _SETTINGS,
        row["id"],
        {"base_currency": code, "deleted_at": None, "modified_at": NOW},
        tenant_id=tenant_id,
    )
    return code


async def _ledger_has_entries(connection: Any, *, tenant_id: UUID) -> bool:
    service = get_service_registry().optional(_POSTING_SERVICE)
    if service is None:
        raise errors.IntegrationError(
            "The base currency cannot change: the accounting posting service is unavailable,"
            " so the ledger cannot be checked"
        )
    return bool(await service.has_entries(connection, tenant_id=tenant_id))


async def guard_base_currency(event: WriteEvent) -> None:
    """Refuse a write that changes the base currency of a ledger with entries."""
    connection, tenant_id = event.connection, event.tenant_id
    if tenant_id is None:  # pragma: no cover - a tenant table always has one
        return
    for change in event.changes:
        new = change.new
        # An upsert that leaves the currency alone on a conflict only ever inserts it.
        inserting = event.op == "insert" or (
            event.op == "upsert" and "base_currency" not in event.assigned
        )
        if inserting and not _stored(new):
            continue
        if event.op == "update" and not event.assigned & {"base_currency", "deleted_at"}:
            continue
        if event.op == "upsert" and not inserting:
            # A first posting may be creating the row right now.
            await _ensure_row(connection, tenant_id=tenant_id)
        # The lock waits for running postings; the reads after it see them.
        row = await connection.fetchrow(f"{_SELECT} FOR NO KEY UPDATE", tenant_id)
        if event.op == "upsert" and inserting and row is not None:
            continue  # the row stays as it is
        stored, proposed = _stored(row), _stored(new)
        if stored == proposed:
            continue
        if not await _ledger_has_entries(connection, tenant_id=tenant_id):
            continue
        current = stored or await fallback_base_currency(
            connection,
            tenant_id=tenant_id,
            services=get_service_registry(),
            features=await stored_features(connection, tenant_id=tenant_id),
        )
        if proposed == current:
            continue  # writing down the currency already in force
        raise errors.ValidationError(
            f"The base currency cannot be changed from {current}: the ledger already has"
            f" entries, and their amounts are stated in {current}. To keep the books in another"
            " currency, set up a new tenant and enter the closing balances there.",
            field_errors=[
                {
                    "field": "base_currency",
                    "code": "invoicing.error.base_currency_fixed",
                    "message": "fixed: the ledger already has entries",
                }
            ],
            code="invoicing.error.base_currency_fixed",
            params={"currency": current},
        )


def register_write_hooks() -> None:
    """Register the guard (idempotent).

    For every tenant: configuration files write the settings of a tenant
    that has Invoicing switched off, too.
    """
    registered = write_hooks.registrations(SETTINGS_TABLE_NAME, "before")
    if not any(item.hook is guard_base_currency for item in registered):
        write_hooks.register(SETTINGS_TABLE_NAME, guard_base_currency, when="before")
