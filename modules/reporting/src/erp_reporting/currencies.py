"""Keeps the currencies of a report's amounts apart (issue #539).

A measure over an amount is made per currency: a group has one line for each
currency its records are in. Nothing is converted. What a limit or "Other"
counts are still groups, not lines.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from erp_core import errors
from erp_core.permissions import PermissionBundle
from erp_core.sdk import EngineHandle, ReadSpec
from erp_core.sdk.query import AmountCurrency, amount_currency, offset_placeholders

from erp_reporting.groups import report_text

__all__ = [
    "MAX_CURRENCIES",
    "Currencies",
    "bound",
    "heading",
    "in_use",
    "measure_name",
    "of_measures",
]

#: More are a mistake in the data, and a report of hundreds of lines per group.
MAX_CURRENCIES: Final = 100


@dataclass(frozen=True, slots=True)
class Currencies:
    """What the measures of a report say about currencies."""

    #: The currency that splits the groups; ``None`` when no measure has one per row.
    split: AmountCurrency | None
    #: Per measure ``field``, ``company`` or ``unknown``; ``None`` when it adds up no amounts.
    kinds: tuple[str | None, ...]


def bound(currency: AmountCurrency, params: Sequence[Any]) -> tuple[str, list[Any]]:
    """The currency as SQL for a statement that binds ``params``, and all it binds."""
    sql = offset_placeholders(currency.sql, len(params))
    return sql, [*params, *currency.params]


def heading(currency: AmountCurrency | None) -> str:
    """What the column of the currency is called: its field, without the document."""
    return "" if currency is None else str(currency.field).rpartition(".")[2]


async def of_measures(
    engine: EngineHandle,
    *,
    bundle: ReadSpec,
    grants: PermissionBundle,
    asked: Sequence[Mapping[str, Any]],
) -> Currencies:
    """The currencies of the measures ``asked`` for; one report has one that splits it."""
    found: list[AmountCurrency | None] = []
    for item in asked:
        name = item.get("field")
        counted = name is None or item.get("measure", "count") == "count"
        found.append(
            None
            if counted
            else await amount_currency(engine, bundle=bundle, grants=grants, name=str(name))
        )
    splits = {item.field: item for item in found if item is not None and item.kind == "field"}
    if len(splits) > 1:
        names = " and ".join(repr(name) for name in splits)
        message = (
            f"The amounts of this report have their currency in different fields ({names}):"
            " make a report for each"
        )
        raise errors.ValidationError(
            message, field_errors=[{"field": "measures", "message": message}]
        )
    return Currencies(
        split=next(iter(splits.values()), None),
        kinds=tuple(None if item is None else item.kind for item in found),
    )


def in_use(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """The currencies of a report with their records, the most used first.

    Amounts in two currencies have no order, so the number of records gives it.
    The records without a currency are last.
    """
    if len(rows) > MAX_CURRENCIES:
        message = (
            f"This report has amounts in more than {MAX_CURRENCIES} currencies: filter the records"
        )
        raise errors.ValidationError(
            message, field_errors=[{"field": "measures", "message": message}]
        )
    found = [{"currency": row["ccy"], "records": int(row["records"])} for row in rows]
    return sorted(
        found, key=lambda item: (item["currency"] is None, -item["records"], item["currency"])
    )


def measure_name(measure: Mapping[str, Any], language: str) -> str:
    """The heading of a measure in a file: ``sum(total)``, with what is known of its currency."""
    name = str(measure["measure"])
    if measure["field"]:
        name = f"{name}({measure['field']})"
    if measure.get("currency") in ("company", "unknown"):
        name += f" ({report_text(f'reporting.currency.{measure["currency"]}', language)})"
    return name
