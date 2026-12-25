"""Fetching rates for a tenant's companies.

The bank is asked between two short transactions, never inside one: the
first reads what is due, the second stores the answer and the log entry. A
person may change the settings in between; the second transaction locks and
rereads them, and an answer to an outdated question is dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from erp_exchange_rates.calendars import expected_day
from erp_exchange_rates.companies import (
    CURRENCY_SERVICE,
    CompanyRates,
    Currencies,
    company_rates,
    conflicting_company,
    ensure_settings,
)
from erp_exchange_rates.conversion import Conversion, offers, rates_into
from erp_exchange_rates.feed import RateFeed, rate_feed
from erp_exchange_rates.providers import PROVIDERS
from erp_exchange_rates.providers.base import DayRates, ProviderError, RateQuery
from erp_exchange_rates.reconcile import Origin, RateKey, Reconciler
from erp_exchange_rates.runs import (
    CONFLICTING_SETTINGS,
    CURRENCY_NOT_OFFERED,
    INTERNAL_ERROR,
    NO_COMPANY_CURRENCY,
    NOT_PUBLISHED,
    Outcome,
    Run,
    find_run,
    open_run,
    record,
)

__all__ = ["FEATURE", "LOOK_BACK", "fetch_due", "fetch_for_person"]

logger = logging.getLogger(__name__)

#: The feature that is available where this module is enabled.
FEATURE: Final = "exchange_rates.automatic"

#: Every fetch reads the days before the newest one again: late and corrected
#: rates arrive with it, and a company turned on after a long closure still
#: finds the last rates.
LOOK_BACK: Final = timedelta(days=13)


async def fetch_due(ctx: Any, *, feed: RateFeed = rate_feed, now: datetime | None = None) -> int:
    """Fetch for every company whose newest expected rates are missing."""
    moment = now or datetime.now(UTC)
    async with ctx.transaction() as tx:
        if not await tx.features.available(FEATURE):
            return 0
        await ensure_settings(tx.connection, tenant_id=ctx.tenant_id, services=tx.services)
        _, companies = await _load(tx)
        due = [company for company in companies if await _is_due(tx, company, moment)]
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


async def _is_due(tx: Any, company: CompanyRates, now: datetime) -> bool:
    if not company.enabled:
        return False
    expected = expected_day(PROVIDERS[company.provider], now)
    if (
        company.latest_rate_date is not None
        and company.latest_rate_date >= expected
        and company.stored_currency == company.base_currency
    ):
        return False
    run = await find_run(
        tx.connection, tenant_id=tx.tenant_id, company_id=company.company_id, expected=expected
    )
    return run is None or run.next_attempt_at is None or run.next_attempt_at <= now


def _settings_problem(company: CompanyRates, companies: Sequence[CompanyRates]) -> Outcome | None:
    """Why the bank need not be asked at all."""
    if company.base_currency is None:
        return Outcome(NO_COMPANY_CURRENCY, "the company has no active base currency")
    # The company whose settings are older goes on; `companies` is in that order.
    earlier = companies[: [item.settings_id for item in companies].index(company.settings_id)]
    other = conflicting_company(company, earlier)
    if other is not None:
        return Outcome(
            CONFLICTING_SETTINGS,
            f"{other.company_name} stores {other.provider} ({other.rate_type}) rates"
            f" into {other.base_currency} already",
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
    question = _Question(
        company,
        RateQuery(company.rate_type, expected - LOOK_BACK, today),
        expected,
        now,
        run_name,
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
        await _finish(ctx, question, answer)
    except Exception as exc:
        logger.exception("storing rates failed for tenant %s", ctx.tenant_id)
        await _finish(ctx, question, Outcome(INTERNAL_ERROR, type(exc).__name__))


async def _finish(ctx: Any, question: _Question, answer: list[DayRates] | Outcome) -> None:
    """Store rates, log and state in one transaction."""
    asked = question.company
    async with ctx.transaction() as tx:
        currencies, companies = await _load(tx, lock=True)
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
    company, query = question.company, question.query
    base = company.base_currency
    if base is None or not days:
        return Outcome(NOT_PUBLISHED)
    usable = [day for day in days if offers(day, base)]
    if not usable:
        return Outcome(CURRENCY_NOT_OFFERED, f"{company.provider} publishes no rates for {base}")
    wanted: dict[RateKey, Conversion] = {}
    for day in usable:
        for code, conversion in rates_into(base, day, currencies.ids.keys()).items():
            wanted[currencies.ids[code], day.day] = conversion
    reconciler = Reconciler(
        tx.connection,
        tx.services.get(CURRENCY_SERVICE),
        tenant_id=tx.tenant_id,
        base=(base, currencies.ids[base]),
        codes=currencies.codes,
    )
    counts = await reconciler.apply(
        wanted,
        Origin(company.provider, company.rate_type, run.id),
        since=query.first,
        until=query.last,
    )
    latest = max(day.day for day in usable)
    covered = {currency for currency, day in wanted if day == latest}
    return Outcome(
        problem=None if latest >= question.expected else NOT_PUBLISHED,
        latest_date=latest,
        counts=counts,
        missing=sorted(
            code
            for code, currency in currencies.ids.items()
            if currency not in covered and code != base
        ),
    )
