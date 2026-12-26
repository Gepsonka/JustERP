"""The schedule and the fetch a person asks for.

The cron fires every hour, for every tenant. That is not how often a bank is
asked: a company is due only when the newest rates its bank should have
published are missing, so on a normal day there is one request, soon after
publication, and none on weekends and holidays. The hourly grid is what
retries a bank that is late or down, in any time zone and through clock
changes. Both jobs wait for the bank, so they run without a transaction.
"""

from __future__ import annotations

from typing import Any, Final

from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled

from erp_exchange_rates.fetching import fetch_due, fetch_for_person

__all__ = [
    "FETCH_DUE_JOB",
    "FETCH_NOW_JOB",
    "REQUEST_QUEUE",
    "SCHEDULE_QUEUE",
    "fetch_due_rates",
    "fetch_now",
    "jobs",
]

#: Module-local registries, loaded by ``ExchangeRatesModule.register``.
jobs = JobRegistry()
schedules = ScheduleRegistry()

FETCH_DUE_JOB: Final = "exchange_rates.fetch_due"
FETCH_NOW_JOB: Final = "exchange_rates.fetch_now"
#: The schedule, one job per tenant, runs on the queue for slow work: a bank
#: that hangs must not hold up mail and ledgers.
SCHEDULE_QUEUE: Final = "long"
#: What a person sets off goes to the one queue requests may send to
#: (``ENGINE_QUEUES`` in ``erp_core.data.components``). It is one job at a time,
#: and it reaches a bank once a minute at most.
REQUEST_QUEUE: Final = "default"


@scheduled(
    "20 * * * *",
    name=FETCH_DUE_JOB,
    queue=SCHEDULE_QUEUE,
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    transaction=False,
    registry=jobs,
    schedule_registry=schedules,
)
async def fetch_due_rates(ctx: Any) -> None:
    """Fetch the rates that should be there and are not."""
    await fetch_due(ctx)


@job(
    name=FETCH_NOW_JOB,
    queue=REQUEST_QUEUE,
    timeout=120.0,
    retries=2,
    base_delay_seconds=5.0,
    transaction=False,
    registry=jobs,
)
async def fetch_now(ctx: Any, run_name: str) -> None:
    """Fetch for the company of one ``RateFetch`` a person created."""
    await fetch_for_person(ctx, run_name)
