"""The base currency is fixed once the ledger has entries (issue #443).

The ledger's amounts are stated in the base currency and carry no mark of
their own, so a change would mix two currencies in one set of books. Two
rules keep that from happening, both on the Invoice Settings row:

- **A posting fixes it.** :func:`book_base_currency` locks the row and
  writes the currency in force into it, so a later change of the company
  or of a country pack no longer moves it. Every submit that computes base
  amounts calls it before reading the currency, and a write hook calls it
  for any other ledger entry.
- **A write that changes it is refused** once the ledger has entries
  (:func:`guard_base_currency`). It is a write hook, so it covers every
  writer: the API, the web form, configuration files, module code and MCP.

Neither turns the bare USD default into a decision nobody made. A posting
that does not state its base currency, such as a journal entry, stores only
a currency somebody chose; without one the setting stays blank, and the
first choice is accepted even when the ledger has entries: their amounts
then count as being in it. Invoices and payments show and store their base
currency, so they fix the default, too.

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

from erp_invoicing.currency import (
    BaseCurrency,
    fallback_base_currency,
    valid_currency_code,
)

__all__ = [
    "SETTINGS_TABLE_NAME",
    "book_base_currency",
    "guard_base_currency",
    "ledger_has_entries",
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
    only_chosen: bool = False,
) -> str:
    """The base currency to post in, held until the transaction ends.

    Call it before anything computes a base amount. The first posting
    stores the currency in force, so nothing else can move it afterwards.
    ``only_chosen`` is for a posting that shows no base currency: it stores
    a currency somebody chose, never the bare default.
    """
    row = await connection.fetchrow(_SELECT, tenant_id)
    if _stored(row) and (code := await _shared(connection, tenant_id=tenant_id)):
        return code
    if row is None:
        await _ensure_row(connection, tenant_id=tenant_id)
    found = await fallback_base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    if only_chosen and not found.chosen:
        return await _shared(connection, tenant_id=tenant_id) or found.code
    # No shared lock first: two first postings upgrading it would deadlock.
    row = await connection.fetchrow(f"{_SELECT} FOR NO KEY UPDATE", tenant_id)
    if code := _stored(row):
        return code
    await update(
        connection,
        _SETTINGS,
        row["id"],
        {"base_currency": found.code, "deleted_at": None, "modified_at": NOW},
        tenant_id=tenant_id,
    )
    return found.code


async def _shared(connection: Any, *, tenant_id: UUID) -> str:
    """The stored currency, share-locked: postings run side by side."""
    return _stored(await connection.fetchrow(f"{_SELECT} FOR SHARE", tenant_id))


def _accounting() -> Any:
    service = get_service_registry().optional(_POSTING_SERVICE)
    if service is None:
        raise errors.IntegrationError(
            "The base currency cannot change: the accounting posting service is unavailable,"
            " so the ledger cannot be checked"
        )
    return service


async def ledger_has_entries(connection: Any, *, tenant_id: UUID) -> bool:
    """Whether the general ledger holds any entry of the tenant."""
    return bool(await _accounting().has_entries(connection, tenant_id=tenant_id))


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
        await _judge_change(event, stored=_stored(row), new=new)


async def _judge_change(event: WriteEvent, *, stored: str, new: Mapping[str, Any] | None) -> None:
    """Refuse the write of ``new`` over a row that states ``stored``, or let it pass."""
    connection, tenant_id, proposed = event.connection, event.tenant_id, _stored(new)
    if tenant_id is None or stored == proposed:
        return
    fallback = await fallback_base_currency(
        connection,
        tenant_id=tenant_id,
        services=get_service_registry(),
        features=await stored_features(connection, tenant_id=tenant_id),
    )
    current = stored or fallback.code
    # Writing down the currency already in force is no change, but blanking
    # a stored one is: the company could move it then.
    if proposed == current:
        return
    chosen = bool(stored) or fallback.chosen
    if chosen and await ledger_has_entries(connection, tenant_id=tenant_id):
        if event.op == "upsert" and new is not None and not str(new["base_currency"] or "").strip():
            # A configuration file exported before the first posting names no
            # currency, so applying it leaves the stored one alone.
            event.assignments["base_currency"] = stored
            return
        raise _fixed(current) if stored else _company_first(fallback)
    if (proposed or fallback.code) != current:
        await _refuse_foreign_drafts(connection, tenant_id=tenant_id, current=current)


def _fixed(current: str) -> errors.ValidationError:
    return errors.ValidationError(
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


def _company_first(base: BaseCurrency) -> errors.ValidationError:
    """Nothing is stored yet, so the company can still move the currency."""
    return errors.ValidationError(
        f"The base currency cannot be changed here: the currency of {base.company} applies"
        f" ({base.code}), and the next posting fixes it. To use another currency, change the"
        f" currency of {base.company} first.",
        field_errors=[
            {
                "field": "base_currency",
                "code": "invoicing.error.base_currency_company",
                "message": "the company's currency applies",
            }
        ],
        code="invoicing.error.base_currency_company",
        params={"currency": base.code, "company": base.company},
    )


async def _refuse_foreign_drafts(connection: Any, *, tenant_id: UUID, current: str) -> None:
    """Draft journal entries keep typed base amounts, which the new base makes wrong.

    An entry does not record the base currency its rates were typed against,
    so its submit could not tell. Draft invoices and payments do, and take a
    new rate instead.
    """
    count = await _accounting().foreign_currency_drafts(connection, tenant_id=tenant_id)
    if not count:
        return
    raise errors.ValidationError(
        f"The base currency cannot be changed from {current} yet. Draft journal entries with"
        f" foreign-currency lines: {count}. Their amounts were converted to {current}. Delete"
        " these drafts, change the base currency, then enter them again.",
        field_errors=[
            {
                "field": "base_currency",
                "code": "invoicing.error.base_currency_drafts",
                "message": "draft journal entries have foreign-currency lines",
            }
        ],
        code="invoicing.error.base_currency_drafts",
        params={"currency": current, "count": count},
    )


def register_write_hooks() -> None:
    """Register the guard (idempotent).

    For every tenant: configuration files write the settings of a tenant
    that has Invoicing switched off, too.
    """
    registered = write_hooks.registrations(SETTINGS_TABLE_NAME, "before")
    if not any(item.hook is guard_base_currency for item in registered):
        write_hooks.register(SETTINGS_TABLE_NAME, guard_base_currency, when="before")
