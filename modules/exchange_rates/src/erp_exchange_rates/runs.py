"""The fetch log and the state on the settings: what an administrator sees."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.i18n import module_translate
from erp_core.naming import allocate_name
from erp_core.sdk import insert, update

from erp_exchange_rates.companies import CompanyRates
from erp_exchange_rates.reconcile import Counts
from erp_exchange_rates.tables import RATE_FETCH, RATE_SETTINGS

__all__ = [
    "BY_PERSON",
    "BY_SCHEDULE",
    "CONFLICTING_SETTINGS",
    "CURRENCY_NOT_OFFERED",
    "INTERNAL_ERROR",
    "NOT_PUBLISHED",
    "NO_COMPANY_CURRENCY",
    "OFF",
    "QUEUED",
    "WAITING",
    "Outcome",
    "Run",
    "find_run",
    "open_run",
    "record",
]

logger = logging.getLogger(__name__)

# ``started_by`` choices.
BY_SCHEDULE: Final = "Schedule"
BY_PERSON: Final = "Person"

# ``RateFetch.status`` choices.
QUEUED: Final = "Queued"
_SUCCEEDED: Final = "Succeeded"
_NOT_PUBLISHED_STATUS: Final = "Not published"
_FAILED: Final = "Failed"

# ``RateSettings.status`` choices.
OFF: Final = "Off"
WAITING: Final = "Waiting"
_UP_TO_DATE: Final = "Up to date"
_OUTDATED: Final = "Outdated"

# ``problem`` choices this module finds itself (the others are
# ``ProviderError.problem`` values).
NOT_PUBLISHED: Final = "Not published yet"
CURRENCY_NOT_OFFERED: Final = "Currency not offered"
NO_COMPANY_CURRENCY: Final = "No company currency"
CONFLICTING_SETTINGS: Final = "Conflicting settings"
INTERNAL_ERROR: Final = "Internal error"

#: Unsuccessful tries for one day before administrators are told. The bank is
#: often an hour late; three hours is worth a message.
TELL_AFTER_ATTEMPTS: Final = 3
#: Hourly tries before the schedule slows down to one in six hours.
_HOURLY_ATTEMPTS: Final = 6
_SLOW_HOURS: Final = 6
#: The schedule fires on the hour grid; the slack keeps a retry on its slot.
_SLACK: Final = timedelta(minutes=10)

#: Text columns are for people: enough to diagnose, never a whole page.
_MAX_DETAILS: Final = 1000

_NAMING_SERIES: Final = "FXF-.YYYY.-.#####"
_FETCH_ENTITY: Final = "exchange_rates.RateFetch"


@dataclass(frozen=True, slots=True)
class Run:
    """One ``RateFetch`` row as the worker needs it."""

    id: UUID
    started_by: str
    status: str
    attempts: int
    next_attempt_at: datetime | None


@dataclass(frozen=True, slots=True)
class Outcome:
    """How a fetch ended; ``problem`` is ``None`` when the rates are current."""

    problem: str | None = None
    details: str | None = None
    latest_date: date | None = None
    counts: Counts = field(default_factory=Counts)
    missing: Sequence[str] = ()


def _run(row: Any) -> Run:
    return Run(
        id=UUID(str(row["id"])),
        started_by=str(row["started_by"]),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        next_attempt_at=row["next_attempt_at"],
    )


async def find_run(
    connection: Any, *, tenant_id: UUID, company_id: UUID, expected: date
) -> Run | None:
    """The schedule's row for one company and publication day."""
    row = await connection.fetchrow(
        "SELECT id, started_by, status, attempts, next_attempt_at FROM exchange_rates.rate_fetch"
        " WHERE tenant_id = $1 AND company = $2 AND expected_date = $3"
        " AND started_by = 'Schedule' AND deleted_at IS NULL",
        tenant_id,
        company_id,
        expected,
    )
    return _run(row) if row is not None else None


async def open_run(
    connection: Any, *, tenant_id: UUID, company_id: UUID, expected: date, name: str | None
) -> Run | None:
    """The row this fetch reports to.

    A person's fetch has its row already (``name``); ``None`` means it was
    handled before, by an earlier delivery of the same message.
    """
    if name is not None:
        row = await connection.fetchrow(
            "SELECT id, started_by, status, attempts, next_attempt_at"
            " FROM exchange_rates.rate_fetch"
            " WHERE tenant_id = $1 AND name = $2 AND status = 'Queued' AND deleted_at IS NULL"
            " FOR UPDATE",
            tenant_id,
            name,
        )
        return _run(row) if row is not None else None
    found = await find_run(
        connection, tenant_id=tenant_id, company_id=company_id, expected=expected
    )
    if found is not None:
        return found
    created = await insert(
        connection,
        RATE_FETCH,
        {
            "name": await allocate_name(connection, tenant_id=tenant_id, series=_NAMING_SERIES),
            "company": company_id,
            "started_by": BY_SCHEDULE,
            "expected_date": expected,
        },
        tenant_id=tenant_id,
    )
    return _run(created)


async def record(
    ctx: Any,
    company: CompanyRates,
    run: Run,
    outcome: Outcome,
    *,
    expected: date,
    now: datetime,
) -> None:
    """Write the outcome to the log and the settings, and tell the administrators."""
    tenant_id = UUID(str(ctx.tenant_id))
    attempts = run.attempts + 1
    if outcome.problem is None:
        status = _SUCCEEDED
    else:
        status = _NOT_PUBLISHED_STATUS if outcome.problem == NOT_PUBLISHED else _FAILED
    retry = run.started_by == BY_SCHEDULE and outcome.problem is not None
    pause = timedelta(hours=1 if attempts < _HOURLY_ATTEMPTS else _SLOW_HOURS)
    await update(
        ctx.connection,
        RATE_FETCH,
        run.id,
        {
            "status": status,
            "provider": company.provider,
            "rate_type": company.rate_type,
            "expected_date": expected,
            "latest_date": outcome.latest_date,
            "attempts": attempts,
            "finished_at": now,
            "next_attempt_at": now + pause - _SLACK if retry else None,
            "problem": outcome.problem,
            "details": outcome.details[:_MAX_DETAILS] if outcome.details else None,
            "rates_added": outcome.counts.added,
            "rates_corrected": outcome.counts.corrected,
            "rates_unchanged": outcome.counts.unchanged,
            "rates_kept": outcome.counts.kept,
            "missing_currencies": ", ".join(outcome.missing) or None,
        },
        tenant_id=tenant_id,
    )
    await _update_settings(
        ctx.connection, company, run, outcome, tenant_id=tenant_id, expected=expected, now=now
    )
    if retry and attempts == TELL_AFTER_ATTEMPTS:
        await _tell_administrators(ctx, company, run, outcome, expected=expected)


async def _update_settings(
    connection: Any,
    company: CompanyRates,
    run: Run,
    outcome: Outcome,
    *,
    tenant_id: UUID,
    expected: date,
    now: datetime,
) -> None:
    latest = outcome.latest_date or company.latest_rate_date
    current = latest is not None and latest >= expected
    values: dict[str, Any] = {
        "checked_at": now,
        "expected_rate_date": expected,
        "latest_rate_date": latest,
    }
    if outcome.latest_date is not None:
        values["stored_currency"] = company.base_currency
    if current:
        # A failed extra fetch does not make current rates old.
        values |= {"status": _UP_TO_DATE, "problem": None}
    elif outcome.problem == NOT_PUBLISHED:
        late = run.started_by == BY_SCHEDULE and run.attempts + 1 >= TELL_AFTER_ATTEMPTS
        late = late or company.status == _OUTDATED
        values |= {"status": _OUTDATED if late else WAITING, "problem": NOT_PUBLISHED}
    else:
        values |= {"status": _FAILED, "problem": outcome.problem}
    await update(connection, RATE_SETTINGS, company.settings_id, values, tenant_id=tenant_id)


async def _tell_administrators(
    ctx: Any, company: CompanyRates, run: Run, outcome: Outcome, *, expected: date
) -> None:
    """One in-app message per company and day, when Notifications is enabled."""
    tenant_id = UUID(str(ctx.tenant_id))
    language = str(
        await ctx.connection.fetchval(
            "SELECT default_language FROM core.tenant WHERE id = $1", tenant_id
        )
        or "en"
    )

    def text(key: str, **values: str) -> str:
        return module_translate("exchange_rates", key, language=language, args=values)

    latest = outcome.latest_date or company.latest_rate_date
    problem = text(f"{_FETCH_ENTITY}.fields.problem.options.{outcome.problem}")
    in_use = (
        text("exchange_rates.warning.in_use", latest=latest.isoformat())
        if latest is not None
        else text("exchange_rates.warning.none_stored")
    )
    summary = text(
        "exchange_rates.warning.summary",
        company=company.company_name,
        provider=company.provider,
        expected=expected.isoformat(),
        problem=problem,
    )
    try:
        # A savepoint: a refused message must not undo the log entry.
        async with ctx.connection.transaction():
            await ctx.features.call(
                "notifications.send",
                ctx.connection,
                tenant_id=tenant_id,
                template="admin_warning",
                context={
                    "title": text("exchange_rates.warning.title"),
                    "message": f"{summary} {in_use}",
                },
                role="Tenant Admin",
                channels=["in_app"],
                link_entity=_FETCH_ENTITY,
                link_id=run.id,
                fallback="skip",
            )
    except errors.DomainError as exc:
        logger.warning("could not tell the administrators of tenant %s: %s", tenant_id, exc)
