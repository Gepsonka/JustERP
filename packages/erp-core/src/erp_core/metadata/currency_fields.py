"""The rules for the currency of an amount: ``options.currency_field`` (issue #539).

An amount without its currency can be added to one in another currency, and
nobody sees it. So the metadata of an amount says where its currency is::

    options: { currency_field: currency_code }         # a field of the same document
    options: { currency_field: parent.currency_code }  # a row: a field of its document
    options: { company_currency: true }                # always in the company's currency

What says neither has an unknown currency.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, Final

__all__ = ["PARENT", "currency_field_problems"]

#: How a row names a field of the document that holds it.
PARENT: Final = "parent."

_AMOUNTS: Final = ("currency", "decimal")
#: What holds a currency code as text.
_CODES: Final = ("data", "select")


def currency_field_problems(definitions: Mapping[str, Mapping[str, Any]]) -> Iterator[str]:
    """What is wrong with the currency options of these entities, by key.

    A row's document may belong to a module that is not here; then only a
    report finds out, and counts the currency as unknown.
    """
    for key, definition in definitions.items():
        for item in definition.get("fields", []):
            options = item.get("options")
            if not isinstance(options, Mapping):
                continue
            named, company = options.get("currency_field"), options.get("company_currency")
            if named is None and company is None:
                continue
            where = f"{key}: field {item['name']!r}"
            if item["type"] not in _AMOUNTS:
                yield f"{where}: only a 'currency' or 'decimal' field has a currency"
            elif company is not None and not isinstance(company, bool):
                yield f"{where}: 'company_currency' must be true or false"
            elif named is None:
                continue
            elif company:
                yield f"{where}: 'currency_field' and 'company_currency' exclude each other"
            elif not isinstance(named, str):
                yield f"{where}: 'currency_field' must be a field name"
            else:
                yield from _named_field_problems(definitions, key, where, named)


def _named_field_problems(
    definitions: Mapping[str, Mapping[str, Any]], key: str, where: str, named: str
) -> Iterator[str]:
    if not named.startswith(PARENT):
        if not _holds_code(definitions[key], named):
            yield f"{where}: 'currency_field' names {named!r}, which is no text field of {key}"
        return
    if not definitions[key].get("is_child", False):
        yield f"{where}: 'currency_field: {named}' is for child entities"
        return
    name = named.removeprefix(PARENT)
    for parent_key, parent in definitions.items():
        rows = (row for row in parent.get("fields", []) if row["type"] == "table")
        if any(row.get("target") == key for row in rows) and not _holds_code(parent, name):
            yield (
                f"{where}: 'currency_field' names {name!r}, which is no text field of {parent_key}"
            )


def _holds_code(definition: Mapping[str, Any], name: str) -> bool:
    fields = definition.get("fields", [])
    return any(row["name"] == name and row["type"] in _CODES for row in fields)
