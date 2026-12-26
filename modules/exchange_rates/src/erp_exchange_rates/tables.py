"""The module's own tables as write targets.

``version`` and ``modified_at`` are listed for the kernel, which stamps them
on every change of an entity row.
"""

from __future__ import annotations

from typing import Final

from erp_core.sdk import Table

__all__ = ["FETCHED_RATE", "RATE_FETCH", "RATE_SETTINGS"]

RATE_SETTINGS: Final = Table(
    "exchange_rates.rate_settings",
    columns=(
        "version",
        "modified_at",
        "name",
        "company",
        "provider",
        "status",
        "problem",
        "latest_rate_date",
        "expected_rate_date",
        "stored_currency",
        "affected_currencies",
        "unquoted_currencies",
        "checked_at",
    ),
)
RATE_FETCH: Final = Table(
    "exchange_rates.rate_fetch",
    columns=(
        "version",
        "modified_at",
        "name",
        "company",
        "started_by",
        "status",
        "provider",
        "rate_type",
        "expected_date",
        "latest_date",
        "attempts",
        "finished_at",
        "next_attempt_at",
        "problem",
        "details",
        "rates_added",
        "rates_corrected",
        "rates_unchanged",
        "rates_kept",
        "affected_currencies",
        "unquoted_currencies",
    ),
)
FETCHED_RATE: Final = Table(
    "exchange_rates.fetched_rate",
    columns=(
        "version",
        "modified_at",
        "name",
        "from_currency",
        "to_currency",
        "rate_date",
        "rate",
        "provider",
        "rate_type",
        "method",
        "published",
        "fetched_at",
        "replaced_by_person",
        "currency_rate",
        "written_version",
        "deleted_at",
        "rate_fetch",
    ),
)
