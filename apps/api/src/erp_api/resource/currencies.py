"""In which currency an amount is, for queries that add amounts up (issue #539).

The metadata of an amount names the field with its currency
(``options.currency_field``, :mod:`erp_core.metadata.currency_fields`). A
report that sums, compares or sorts amounts asks here for that currency as an
SQL expression and keeps the currencies apart.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from erp_core import errors
from erp_core.custom_values import custom_value_sql
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, CompiledField
from erp_core.metadata.currency_fields import PARENT
from erp_core.permissions import PermissionBundle
from erp_core.sdk.query import AmountCurrency

from erp_api.resource.common import _check_identifier
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _qualified,
    _read_spec,
    _readable_names,
)
from erp_api.resource.filters import _follow_links, _resolve_link_column

__all__ = ["amount_currency", "places_sql"]

_UNKNOWN = AmountCurrency(kind="unknown")
#: What a statement here calls the document of a row.
_DOCUMENT = "__document"


async def amount_currency(
    engine: EngineHandle, *, bundle: CompiledRequest, grants: PermissionBundle, name: str
) -> AmountCurrency | None:
    """The currency of the amounts in ``name``, or ``None`` when it holds no amounts.

    ``name`` is a field of ``bundle`` or of a linked document (``link.field``)
    that the caller may read. 400 when they may not read the field that holds
    the currency: without it nobody could tell the amounts apart.
    """
    prefix, dot, leaf = name.rpartition(".")
    entity = bundle.entity
    if dot:
        hops = await _follow_links(
            engine, bundle=bundle, grants=grants, segments=name.split("."), path="$"
        )
        entity = hops[-1].target.entity
    kind, named = _stated(entity, leaf)
    if kind != "field":
        return None if kind is None else AmountCurrency(kind=kind)
    if not dot and named.startswith(PARENT):
        return await _of_document(engine, bundle, grants, name, named.removeprefix(PARENT))
    declared = _code_field(entity, named)
    if declared is None:
        return _UNKNOWN
    if dot:
        path = f"{prefix}.{named}"
        value, params = await _resolve_link_column(engine, bundle=bundle, grants=grants, name=path)
        return AmountCurrency(kind="field", field=path, sql=_code(value), params=tuple(params))
    readable = _readable_names(
        grants, engine=engine, entity_key=entity.key, spec=bundle.spec, compiled=entity
    )
    if named not in readable:
        raise _unreadable(name, named)
    return _found(named, [_value(bundle.table_name, declared)], engine.tenant_id)


def _stated(
    entity: CompiledEntity, name: str
) -> tuple[Literal["field", "company", "unknown"] | None, str]:
    """What the metadata says of the currency of ``name``, and the field it names."""
    amount = _field(entity, name)
    if amount is None:
        return None, ""
    options = amount.options or {}
    if options.get("company_currency") is True:
        return "company", ""
    named = options.get("currency_field")
    if isinstance(named, str):
        return "field", named
    return ("unknown" if amount.type == "currency" else None), ""


async def _of_document(
    engine: EngineHandle, bundle: CompiledRequest, grants: PermissionBundle, name: str, named: str
) -> AmountCurrency:
    """The currency of a row's amount, from the document that holds the row.

    A row has one document, whatever type it is, so at most one of the types finds it.
    """
    found: list[str] = []
    for parent_key in grants.parents:
        try:
            parent, _ = await _read_spec(engine.tx, engine.tenant_id, parent_key)
        except errors.NotFound:
            continue  # An inactive type: none of its rows are visible.
        declared = _code_field(parent.entity, named)
        if declared is None:
            continue
        # Who sees the row may see the document, and with it every field of level 0.
        if declared.permlevel > 0 and named not in _readable_names(
            await _bundle_for(engine, parent_key),
            engine=engine,
            entity_key=parent_key,
            spec=parent.spec,
            compiled=parent.entity,
        ):
            raise _unreadable(name, f"{PARENT}{named}")
        found.append(
            f'(SELECT {_value(_DOCUMENT, declared)} FROM {_qualified(parent)} AS "{_DOCUMENT}"'  # noqa: S608 identifiers from metadata, values bound
            f' WHERE "{_DOCUMENT}"."tenant_id" = $1'
            f' AND "{_DOCUMENT}"."id" = "{bundle.table_name}"."parent_id")'
        )
    return _found(f"{PARENT}{named}", found, engine.tenant_id) if found else _UNKNOWN


def _found(field: str, values: list[str], tenant_id: UUID) -> AmountCurrency:
    sql = _code(values[0] if len(values) == 1 else f"COALESCE({', '.join(values)})")
    return AmountCurrency(
        kind="field", field=field, sql=sql, params=(tenant_id,) if "$1" in sql else ()
    )


def _code(value: str) -> str:
    """``huf`` and ``HUF`` are one currency, and a blank is none."""
    return f"NULLIF(UPPER(BTRIM({value})), '')"


def _value(table: str, field: CompiledField) -> str:
    if field.storage == "custom":
        key = _check_identifier("custom key", field.name)
        return custom_value_sql(key, "text", tenant="$1", table=table)
    return f'"{table}"."{_check_identifier("column", field.name)}"'


def _field(entity: CompiledEntity, name: str) -> CompiledField | None:
    return next((field for field in entity.fields if field.name == name), None)


def _code_field(entity: CompiledEntity, name: str) -> CompiledField | None:
    """The field when it holds text; a customization may have changed or removed it."""
    field = _field(entity, name)
    stored = field is not None and field.type in ("data", "select") and not field.holds_id
    return field if stored else None


def _unreadable(name: str, currency_field: str) -> errors.ValidationError:
    message = (
        f"The amounts of {name!r} can't be told apart: their currency"
        f" ({currency_field!r}) is not readable for your roles"
    )
    return errors.ValidationError(message, field_errors=[{"field": name, "message": message}])


#: How the first measure of a whole group follows from those of its currencies.
_WHOLE: dict[str, str] = {"count": "SUM", "sum": "SUM", "min": "MIN"}


def places_sql(lines: str, *, by_date: bool, measure: str, split: bool) -> str:
    """``lines`` with the ``place`` of the group each belongs to.

    ``lines`` selects ``gkey``, ``ccy`` and ``v0`` (the first measure), one line
    per group and currency. All lines of a group have one place, so a limit on
    the place counts groups, however many currencies they are in. By date the
    newest is first, after the group without a date. Else the largest is, by
    ``measure``; when ``v0`` itself is ``split`` by currency, 5 EUR and 1000 HUF
    can't be compared, so a group has the best of the places its lines have
    among the amounts in the same currency.
    """
    if by_date:
        return (
            "SELECT *, DENSE_RANK() OVER (ORDER BY gkey DESC NULLS FIRST) AS place"  # noqa: S608 the caller's statement
            f" FROM ({lines}) AS lines"
        )
    if split:
        ranked = (
            "SELECT *, RANK() OVER (PARTITION BY ccy ORDER BY v0 DESC NULLS LAST) AS own"  # noqa: S608 the caller's statement
            f" FROM ({lines}) AS lines"
        )
        best, order = "MIN(own) OVER (PARTITION BY gkey)", "ASC"
    else:
        ranked = lines
        best, order = f"{_WHOLE.get(measure, 'MAX')}(v0) OVER (PARTITION BY gkey)", "DESC"
    return (
        f"SELECT *, DENSE_RANK() OVER (ORDER BY best {order} NULLS LAST, gkey ASC NULLS LAST)"  # noqa: S608 the caller's statement
        f" AS place FROM (SELECT *, {best} AS best FROM ({ranked}) AS ranked) AS compared"
    )
