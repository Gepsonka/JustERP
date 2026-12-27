"""Attacks on the exchange rate jobs (``isolation_kit``, issue #458).

The module has no routes of its own: what it takes from outside is the message
that asks for a fetch.
"""

from __future__ import annotations

from functools import partial

from erp_exchange_rates import jobs
from erp_exchange_rates.feed import RateFeed
from erp_exchange_rates.fetching import fetch_for_person
from isolation_kit import Company, Job
from rates_helpers import Bank

SETTINGS = "exchange_rates.RateSettings"
FETCH = "exchange_rates.RateFetch"
ROUTES: list[object] = []
#: The banks answer from recordings.
PATCHES = (
    (
        jobs,
        "fetch_for_person",
        partial(fetch_for_person, feed=RateFeed(make_sender=Bank().sender)),
    ),
)


async def _company_with_rates(c: Company) -> str:
    """A company in HUF that has automatic rates switched on."""
    made = await c.create("core.Company", {"company_name": c.unique("rates-"), "currency": "HUF"})
    listed = await c.ok("GET", f"/api/v1/resource/{SETTINGS}", params={"limit": 100})
    settings = next(row for row in listed["items"] if row["company"] == made["id"])
    await c.ok(
        "PATCH",
        f"/api/v1/resource/{SETTINGS}/{settings['id']}",
        json={"enabled": True, "version": settings["version"]},
    )
    return str(made["id"])


async def _asked_for(c: Company) -> str:
    """A fetch a person asked for: its name, which the message carries."""
    # Names count up per company, so B needs one that A has not used: its
    # second. Only one fetch per company may wait.
    for _ in range(1 if c.tag == "A" else 2):
        run = await c.create(FETCH, {"company": await _company_with_rates(c)})
    return str(run["name"])


JOBS = [Job(jobs.fetch_now, _asked_for)]
