"""What people do: change the settings, ask for a fetch, enter a rate."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final

from erp_core import errors
from erp_core.data.write_hooks import WriteWhen
from erp_core.sdk import WriteEvent, WriteHook, queue_send, update, update_where, write_hooks
from erp_core.services import get_service_registry

from erp_exchange_rates.companies import (
    CURRENCY_SERVICE,
    CompanyRates,
    Currencies,
    company_rates,
    conflicting_company,
    ensure_settings,
    rival_company,
)
from erp_exchange_rates.fetching import FEATURE
from erp_exchange_rates.jobs import FETCH_DUE_JOB, FETCH_NOW_JOB, REQUEST_QUEUE
from erp_exchange_rates.providers import PROVIDERS
from erp_exchange_rates.runs import (
    CONFLICTING_SETTINGS,
    FAILED,
    IMPLAUSIBLE,
    NO_COMPANY_CURRENCY,
    OFF,
    WAITING,
    allow_retry,
)
from erp_exchange_rates.storing import MANUAL_SOURCE
from erp_exchange_rates.tables import FETCHED_RATE, RATE_SETTINGS

__all__ = [
    "check_fetch_allowed",
    "check_settings",
    "fetch_for_new_currency",
    "label_persons_rate",
    "lock_settings",
    "mark_replaced",
    "queue_fetch",
    "refuse_log_change",
    "register_write_hooks",
    "settle_held_back",
]

MODULE: Final = "exchange_rates"
_CURRENCY_RATE: Final = "masterdata.CurrencyRate"
_WHAT_TO_FETCH: Final = ("enabled", "provider", "rate_type", "base_currency")
#: What makes a changed rate a person's own.
_RATE_FIELDS: Final = ("from_currency", "to_currency", "rate_date", "rate")


def _refuse(field: str, code: str, message: str, **params: str) -> errors.ValidationError:
    key = f"exchange_rates.error.{code}"
    return errors.ValidationError(
        message,
        field_errors=[{"field": field, "code": key, "message": message}],
        code=key,
        params=params,
    )


async def _companies(ctx: Any, *, lock: bool = False) -> tuple[Currencies, list[CompanyRates]]:
    connection = ctx.engine.tx.connection
    currencies = await Currencies.load(
        connection, ctx.services.get(CURRENCY_SERVICE), tenant_id=ctx.tenant_id
    )
    companies = await company_rates(
        connection,
        tenant_id=ctx.tenant_id,
        currencies=currencies,
        services=ctx.services,
        lock=lock,
    )
    return currencies, companies


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
async def lock_settings(_doc: dict[str, Any], ctx: Any) -> None:
    """Lock every settings row before one is written, in the order a fetch does.

    Two companies turned on at the same moment are then compared one after the
    other, and the second one sees the first.
    """
    await _companies(ctx, lock=True)


async def check_settings(doc: dict[str, Any], ctx: Any) -> None:
    """The provider publishes the rate type; companies sharing a currency agree.

    Runs after the settings were stored (they still roll back), so the base
    currency is worked out in one place, from the stored row.
    """
    provider = PROVIDERS[str(doc["provider"])]
    if doc["rate_type"] not in provider.rate_types:
        raise _refuse(
            "rate_type",
            "rate_type_not_published",
            f"{provider.code} does not publish {doc['rate_type']} rates",
            provider=provider.code,
        )
    if not doc.get("enabled"):
        return
    _, companies = await _companies(ctx)
    company = next(item for item in companies if str(item.company_id) == str(doc["company"]))
    if company.base_currency is None:
        raise _refuse(
            "base_currency",
            "no_base_currency",
            "Choose a base currency: the company has none, or it is not active in Master data",
        )
    other = conflicting_company(company, companies)
    if other is not None:
        raise _refuse(
            "provider",
            "conflicting_settings",
            f"{other.company_name} already stores {other.provider} ({other.rate_type}) rates into"
            f" {other.base_currency}: companies with the same base currency share their rates",
            company=other.company_name,
            provider=other.provider,
            currency=str(other.base_currency),
        )


async def reset_state(event: WriteEvent) -> None:
    """Changed settings start over; turning them on fetches without waiting an hour."""
    for change in event.changes:
        old, new = change.old, change.new
        if new is None or not any(name in event.assigned for name in _WHAT_TO_FETCH):
            continue
        if old is not None and all(str(old[name]) == str(new[name]) for name in _WHAT_TO_FETCH):
            continue
        event.assignments.update(
            status=WAITING if new["enabled"] else OFF,
            problem=None,
            affected_currencies=None,
            latest_rate_date=None,
            expected_rate_date=None,
        )
        if old is not None and str(old["base_currency"]) != str(new["base_currency"]):
            event.assignments["stored_currency"] = None
        if event.tenant_id is not None and new["enabled"]:
            await allow_retry(
                event.connection, tenant_id=event.tenant_id, company_ids=[new["company"]]
            )
            await _fetch_soon(event.connection, event.tenant_id)


async def _fetch_soon(connection: Any, tenant_id: Any) -> None:
    """Let the worker look what is due, without waiting for the hour."""
    await queue_send(
        connection,
        REQUEST_QUEUE,
        {"handler": FETCH_DUE_JOB, "tenant_id": str(tenant_id), "payload": {}},
    )


async def follow_company(event: WriteEvent) -> None:
    """A new company gets its settings; a changed currency shows in them at once."""
    if event.tenant_id is None:
        return
    services = get_service_registry()
    if event.op == "insert":
        await ensure_settings(event.connection, tenant_id=event.tenant_id, services=services)
        return
    changed = {
        change.new["id"]
        for change in event.changes
        if change.old is not None
        and change.new is not None
        and any(change.old[name] != change.new[name] for name in ("currency", "country"))
    }
    if not changed:
        return
    currencies = await Currencies.load(
        event.connection, services.get(CURRENCY_SERVICE), tenant_id=event.tenant_id
    )
    companies = await company_rates(
        event.connection,
        tenant_id=event.tenant_id,
        currencies=currencies,
        services=services,
        lock=True,
    )
    moved = [
        company
        for company in companies
        if company.company_id in changed and company.stored_currency != company.base_currency
    ]
    for company in moved:
        values: dict[str, Any] = {"stored_currency": None}
        if company.enabled:
            values |= _state_after_move(company, companies)
        await update(event.connection, RATE_SETTINGS, company.settings_id, values)
    if moved:
        await allow_retry(
            event.connection,
            tenant_id=event.tenant_id,
            company_ids=[company.company_id for company in moved],
        )
        await _fetch_soon(event.connection, event.tenant_id)


def _state_after_move(company: CompanyRates, companies: list[CompanyRates]) -> dict[str, Any]:
    if company.base_currency is None:
        problem: str | None = NO_COMPANY_CURRENCY
    else:
        problem = CONFLICTING_SETTINGS if rival_company(company, companies) else None
    return {
        "status": FAILED if problem else WAITING,
        "problem": problem,
        "affected_currencies": None,
        "latest_rate_date": None,
        "expected_rate_date": None,
    }


def register_write_hooks() -> None:
    """Register the module's table hooks (idempotent)."""
    wanted: tuple[tuple[str, WriteHook, WriteWhen], ...] = (
        (RATE_SETTINGS.name, reset_state, "before"),
        ("core.company", follow_company, "after"),
    )
    for table, hook, when in wanted:
        known = write_hooks.registrations(table, when)
        if not any(registration.hook is hook for registration in known):
            write_hooks.register(table, hook, when=when, module=MODULE)


# ---------------------------------------------------------------------------
# Fetch now
# ---------------------------------------------------------------------------
async def check_fetch_allowed(doc: dict[str, Any], ctx: Any) -> None:
    """Only for a company whose automatic rates are on, one at a time."""
    _, companies = await _companies(ctx, lock=True)
    company = next((c for c in companies if str(c.company_id) == str(doc["company"])), None)
    if company is None or not company.enabled:
        raise _refuse("company", "turned_off", "Automatic rates are turned off for this company")
    waiting = await ctx.engine.tx.connection.fetchval(
        "SELECT name FROM exchange_rates.rate_fetch"
        " WHERE tenant_id = $1 AND company = $2 AND status = 'Queued' AND deleted_at IS NULL"
        " AND created_at > now() - interval '10 minutes'",
        ctx.tenant_id,
        company.company_id,
    )
    if waiting is not None:
        raise _refuse(
            "company",
            "already_queued",
            f"A fetch for this company is already waiting: {waiting}",
            fetch=str(waiting),
        )


async def refuse_log_change(_doc: dict[str, Any], _ctx: Any) -> None:
    """The fetch log is written by the worker only."""
    raise _refuse("company", "log_is_fixed", "The log of rate fetches cannot be changed")


async def queue_fetch(doc: dict[str, Any], ctx: Any) -> None:
    """Hand the new ``RateFetch`` to the worker (sent when the request commits)."""
    await queue_send(
        ctx.engine.tx.connection,
        REQUEST_QUEUE,
        {
            "handler": FETCH_NOW_JOB,
            "tenant_id": str(ctx.tenant_id),
            "payload": {"kwargs": {"run_name": doc["name"]}},
        },
    )


# ---------------------------------------------------------------------------
# Rates people enter
# ---------------------------------------------------------------------------
async def label_persons_rate(doc: dict[str, Any], ctx: Any) -> None:
    """Name the source "Manual" when a person enters or changes a rate without one."""
    if not await ctx.features.available(FEATURE):
        return
    if ctx.document_id is None:
        if not doc.get("source"):
            doc["source"] = MANUAL_SOURCE
        return
    before = await ctx.get(_CURRENCY_RATE, ctx.document_id)
    if doc.get("source") != before.get("source"):
        return
    if any(_comparable(doc[name]) != _comparable(before[name]) for name in _RATE_FIELDS):
        doc["source"] = MANUAL_SOURCE


def _comparable(value: Any) -> Any:
    """Equal for a stored value and its text form (``1.50`` and ``1.5``)."""
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return str(value)


async def mark_replaced(_doc: dict[str, Any], ctx: Any) -> None:
    """Show at once that a person replaced an automatic rate."""
    if await ctx.features.available(FEATURE):
        await update_where(
            ctx.engine.tx.connection,
            FETCHED_RATE,
            {"replaced_by_person": True},
            {"currency_rate": ctx.document_id, "replaced_by_person": False},
        )


async def settle_held_back(_doc: dict[str, Any], ctx: Any) -> None:
    """A person's rate may answer a held back one: look again now, not in hours."""
    if not await ctx.features.available(FEATURE):
        return
    connection = ctx.engine.tx.connection
    rows = await connection.fetch(
        "SELECT company FROM exchange_rates.rate_settings"
        " WHERE tenant_id = $1 AND enabled AND problem = $2 AND deleted_at IS NULL",
        ctx.tenant_id,
        IMPLAUSIBLE,
    )
    companies = [row["company"] for row in rows]
    # Only the first of many imported rates finds a pause to end.
    if companies and await allow_retry(connection, tenant_id=ctx.tenant_id, company_ids=companies):
        await _fetch_soon(connection, ctx.tenant_id)


async def fetch_for_new_currency(doc: dict[str, Any], ctx: Any) -> None:
    """An active currency gets its rate now, not on the next business day."""
    if doc.get("active") and await ctx.features.available(FEATURE):
        await _fetch_soon(ctx.engine.tx.connection, ctx.tenant_id)
