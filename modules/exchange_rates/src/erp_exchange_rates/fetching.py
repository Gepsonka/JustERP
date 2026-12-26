"""Fetching rates for a tenant's companies.

The bank is asked between two short transactions, never inside one: the
first reads what is due, the second stores the answer and the log entry. A
person may change the settings in between; the second transaction locks and
rereads them, and an answer to an outdated question is dropped.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import asyncpg

from erp_exchange_rates.calendars import expected_day
from erp_exchange_rates.companies import (
    CURRENCY_SERVICE,
    CompanyRates,
    Currencies,
    company_rates,
    ensure_settings,
    rival_company,
)
from erp_exchange_rates.conversion import Conversion, offers, rates_into
from erp_exchange_rates.feed import RateFeed, rate_feed
from erp_exchange_rates.plausibility import HeldBack, RateKey
from erp_exchange_rates.providers import PROVIDERS
from erp_exchange_rates.providers.base import DayRates, ProviderError, RateQuery
from erp_exchange_rates.runs import (
    CONFLICTING_SETTINGS,
    CURRENCY_NOT_OFFERED,
    IMPLAUSIBLE,
    INTERNAL_ERROR,
    NO_COMPANY_CURRENCY,
    NOT_PUBLISHED,
    RATES_IN_USE,
    SETTINGS_PROBLEMS,
    SOME_MISSING,
    Outcome,
    Run,
    find_run,
    open_run,
    record,
)
from erp_exchange_rates.storing import Origin, newest_stored_day, store_rates

__all__ = ["FEATURE", "LOOK_BACK", "fetch_due", "fetch_for_person"]

logger = logging.getLogger(__name__)

#: The feature that is available where this module is enabled.
FEATURE: Final = "exchange_rates.automatic"

#: Every fetch reads the days before the newest one again: late and corrected
#: rates arrive with it, and a company turned on after a long closure still
#: finds the last rates.
LOOK_BACK: Final = timedelta(days=13)
#: After a longer gap (an outage, a company turned off for a while) the fetch
#: reaches back to the last stored day, as far as the ECB's file goes.
MAX_LOOK_BACK: Final = timedelta(days=89)

#: Waiting for a row somebody else is changing: shorter than Postgres's own
#: deadlock check (1 s), so of a fetch and a person the fetch always gives way.
_LOCK_TIMEOUT: Final = "500ms"
_GIVE_WAY: Final = (asyncpg.LockNotAvailableError, asyncpg.DeadlockDetectedError)
_STORE_ATTEMPTS: Final = 5


async def fetch_due(ctx: Any, *, feed: RateFeed = rate_feed, now: datetime | None = None) -> int:
    """Fetch for every company whose newest expected rates are missing."""
    moment = now or datetime.now(UTC)
    async with ctx.transaction() as tx:
        if not await tx.features.available(FEATURE):
            return 0
        await ensure_settings(tx.connection, tenant_id=ctx.tenant_id, services=tx.services)
        currencies, companies = await _load(tx)
        due = [
            company
            for company in companies
            if await _is_due(tx, company, companies, currencies, moment)
        ]
    for company in due:
        await _fetch(ctx, company, companies, feed=feed, now=moment, run_name=None)
    return len(due)


async def fetch_for_person(
    ctx: Any, run_name: str, *, feed: RateFeed = rate_feed, now: datetime | None = None
) -> None:
    """Carry out the fetch a person asked for by creating a ``RateFetch``."""
    async with ctx.transaction() as tx:
        if not await tx.features.available(FEATURE):
            return
        company_id = await tx.connection.fetchval(
            "SELECT company FROM exchange_rates.rate_fetch"
            " WHERE tenant_id = $1 AND name = $2 AND status = 'Queued' AND deleted_at IS NULL",
            ctx.tenant_id,
            run_name,
        )
        _, companies = await _load(tx)
    for company in companies:
        if company.company_id == company_id:
            await _fetch(
                ctx,
                company,
                companies,
                feed=feed,
                now=now or datetime.now(UTC),
                run_name=run_name,
            )


async def _load(tx: Any, *, lock: bool = False) -> tuple[Currencies, list[CompanyRates]]:
    service = tx.services.get(CURRENCY_SERVICE)
    currencies = await Currencies.load(tx.connection, service, tenant_id=tx.tenant_id)
    companies = await company_rates(
        tx.connection,
        tenant_id=tx.tenant_id,
        currencies=currencies,
        services=tx.services,
        lock=lock,
    )
    return currencies, companies


async def _is_due(
    tx: Any,
    company: CompanyRates,
    companies: Sequence[CompanyRates],
    currencies: Currencies,
    now: datetime,
) -> bool:
    """Whether something is missing that the bank should have by now."""
    if not company.enabled:
        return False
    expected = expected_day(PROVIDERS[company.provider], now)
    run = await find_run(
        tx.connection, tenant_id=tx.tenant_id, company_id=company.company_id, expected=expected
    )
    if run is not None and run.next_attempt_at is not None and run.next_attempt_at > now:
        solved = run.problem in SETTINGS_PROBLEMS and _settings_problem(company, companies) is None
        if not solved:
            return False
    if (
        company.latest_rate_date is None
        or company.latest_rate_date < expected
        or company.stored_currency != company.base_currency
        or company.problem is not None
    ):
        return True
    return await _has_gap(tx, company, currencies)


async def _has_gap(tx: Any, company: CompanyRates, currencies: Currencies) -> bool:
    """Whether an active currency lacks its newest rate without a known reason.

    It was activated after the fetch, or somebody deleted the rate.
    """
    day = company.latest_rate_date
    base = currencies.ids[str(company.base_currency)]
    service = tx.services.get(CURRENCY_SERVICE)
    asked = {"tenant_id": tx.tenant_id, "to_currency": base, "since": day, "until": day}
    stored = await service.stored_rates(tx.connection, **asked)
    entered = await service.persons_rates(tx.connection, **asked)
    covered = {currencies.codes.get(rate.from_currency) for rate in stored}
    covered |= {currencies.codes.get(rate.currency) for rate in entered}
    return bool(currencies.ids.keys() - covered - company.unquoted - {company.base_currency})


def _settings_problem(company: CompanyRates, companies: Sequence[CompanyRates]) -> Outcome | None:
    """Why the bank need not be asked at all."""
    if company.base_currency is None:
        return Outcome(NO_COMPANY_CURRENCY, "the company has no active base currency")
    rival = rival_company(company, companies)
    if rival is not None:
        return Outcome(
            CONFLICTING_SETTINGS,
            f"{rival.company_name} stores {rival.provider} ({rival.rate_type}) rates"
            f" into {rival.base_currency} already",
        )
    return None


@dataclass(frozen=True, slots=True)
class _Question:
    """What one fetch asks, fixed before the bank is called."""

    company: CompanyRates
    query: RateQuery
    #: The newest day the bank should have published.
    expected: date
    now: datetime
    #: Name of the ``RateFetch`` a person created; ``None`` for the schedule.
    run_name: str | None


async def _fetch(
    ctx: Any,
    company: CompanyRates,
    companies: Sequence[CompanyRates],
    *,
    feed: RateFeed,
    now: datetime,
    run_name: str | None,
) -> None:
    """Ask the bank for one company and store what it says."""
    provider = PROVIDERS[company.provider]
    expected = expected_day(provider, now)
    today = now.astimezone(provider.timezone).date()
    first = await _first_day(ctx, company, expected)
    question = _Question(
        company, RateQuery(company.rate_type, first, today), expected, now, run_name
    )
    answer: list[DayRates] | Outcome | None = _settings_problem(company, companies)
    if answer is None:
        try:
            answer = await feed.rates(provider, question.query, fresh=run_name is not None)
        except ProviderError as exc:
            answer = Outcome(exc.problem, exc.details)
        except Exception as exc:
            logger.exception("provider %s failed", provider.code)
            answer = Outcome(INTERNAL_ERROR, type(exc).__name__)
    try:
        await _finish_politely(ctx, question, answer)
    except _GIVE_WAY:
        busy = Outcome(RATES_IN_USE, "another transaction held a rate the whole time")
        await _finish(ctx, question, busy)
    except Exception as exc:
        logger.exception("storing rates failed for tenant %s", ctx.tenant_id)
        await _finish(ctx, question, Outcome(INTERNAL_ERROR, type(exc).__name__))


async def _first_day(ctx: Any, company: CompanyRates, expected: date) -> date:
    """Two weeks back, or to the last stored day when that is longer ago."""
    first = expected - LOOK_BACK
    if company.base_currency is None:
        return first
    async with ctx.transaction() as tx:
        currencies = await Currencies.load(
            tx.connection, tx.services.get(CURRENCY_SERVICE), tenant_id=tx.tenant_id
        )
        base = currencies.ids.get(company.base_currency)
        newest = (
            await newest_stored_day(tx.connection, tenant_id=tx.tenant_id, base=base)
            if base is not None
            else None
        )
    return max(min(first, newest or first), expected - MAX_LOOK_BACK)


async def _finish_politely(ctx: Any, question: _Question, answer: list[DayRates] | Outcome) -> None:
    """:func:`_finish`, starting over when a person holds a rate it needs."""
    for attempt in range(1, _STORE_ATTEMPTS):
        try:
            await _finish(ctx, question, answer)
        except _GIVE_WAY:
            await asyncio.sleep(attempt / 2)
        else:
            return
    await _finish(ctx, question, answer)


async def _finish(ctx: Any, question: _Question, answer: list[DayRates] | Outcome) -> None:
    """Store rates, log and state in one transaction."""
    asked = question.company
    async with ctx.transaction() as tx:
        currencies, companies = await _load(tx, lock=True)
        await tx.connection.execute("SELECT set_config('lock_timeout', $1, true)", _LOCK_TIMEOUT)
        company = next((c for c in companies if c.settings_id == asked.settings_id), None)
        if company is None:
            return
        changed = company.choice != asked.choice
        if changed and question.run_name is None:
            return  # the schedule comes back within the hour with the new settings
        run = await open_run(
            tx.connection,
            tenant_id=ctx.tenant_id,
            company_id=company.company_id,
            expected=question.expected,
            name=question.run_name,
        )
        if run is None:
            return
        if changed:
            outcome = Outcome(CONFLICTING_SETTINGS, "the settings changed during the fetch")
        elif isinstance(answer, Outcome):
            outcome = answer
        else:
            outcome = await _store(tx, question, currencies, answer, run)
        await record(tx, company, run, outcome, expected=question.expected, now=question.now)


async def _store(
    tx: Any, question: _Question, currencies: Currencies, days: Sequence[DayRates], run: Run
) -> Outcome:
    """Write the published rates into the company's base currency."""
    company = question.company
    base = company.base_currency
    if base is None or not days:
        return Outcome(NOT_PUBLISHED)
    usable = sorted((day for day in days if offers(day, base)), key=lambda day: day.day)
    if not usable:
        return Outcome(CURRENCY_NOT_OFFERED, f"{company.provider} publishes no rates for {base}")
    codes_by_day = {day.day: rates_into(base, day, currencies.ids.keys()) for day in usable}
    wanted: dict[RateKey, Conversion] = {
        (currencies.ids[code], day): conversion
        for day, conversions in codes_by_day.items()
        for code, conversion in conversions.items()
    }
    stored = await store_rates(
        tx.connection,
        tx.services.get(CURRENCY_SERVICE),
        wanted,
        Origin(company.provider, company.rate_type, run.id),
        tenant_id=tx.tenant_id,
        base=currencies.ids[base],
        accept_changes=run.accept_changes,
    )
    latest = usable[-1].day
    quoted = codes_by_day[latest].keys()
    usual = {
        code
        for day, conversions in codes_by_day.items()
        if day >= latest - LOOK_BACK
        for code in conversions
    }
    held = {currencies.codes[item.currency] for item in stored.held_back}
    if held:
        problem: str | None = IMPLAUSIBLE
    elif usual - quoted:
        problem = SOME_MISSING
    else:
        problem = None if latest >= question.expected else NOT_PUBLISHED
    return Outcome(
        problem=problem,
        details=_details(stored.held_back, currencies),
        latest_date=latest,
        counts=stored.counts,
        affected=sorted(held | (usual - quoted)),
        unquoted=sorted(currencies.ids.keys() - usual - {base}),
    )


def _details(held_back: Sequence[HeldBack], currencies: Currencies) -> str | None:
    """The rates that were not stored, for the person who has to judge them."""
    lines = [
        f"{currencies.codes[item.currency]} on {item.day}: {item.rate}, last rate {item.last:.12g}"
        for item in held_back
    ]
    return "\n".join(lines) or None
