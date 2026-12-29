"""Small generic aggregation for the first dashboard charts (issue #178).

``GET /api/v1/resource/{entity}/aggregate`` groups an entity's visible
rows by one whitelisted field and reduces each group with ``count``,
``sum``, ``avg``, ``min`` or ``max``::

    /api/v1/resource/crm.Customer/aggregate?group_by=status&measure=count

``group_by`` must be a readable ``select``, ``check``, ``link``,
``date`` or ``datetime`` field; ``date``/``datetime`` fields bucket by
``bucket=day|week|month|year`` (default ``month``). ``sum``/``avg``/
``min``/``max`` need ``field``, a readable numeric field (``int``,
``decimal``, ``currency``, ``percent``, ``quantity``); ``count`` ignores
``field``. Unknown or unreadable fields are 400, never 404: the entity
itself is resolved first, so entity probing still reads 404 exactly
like the list endpoint.

The caller needs the ``read`` grant; tenant scope, the soft-delete
guard, record rules and the ``filters`` DSL apply exactly as in the
list endpoint. Groups whose measure is NULL are handled per measure:
``sum`` reads them as 0 (``COALESCE``); ``avg``, ``min`` and ``max``
leave them out, and the tail fold and ``total`` below stay consistent
with that. Date buckets come back oldest-first; when there are more
buckets than ``limit``, the most recent ``limit`` buckets are kept
(still oldest-first) and the rest are dropped, never folded into an
other point (an other point would break a time axis).

At most 50 groups come back for other fields (``limit`` capped, the
rest folded into a single ``{"key": "__other__", "label": "Other",
"value": ..., "other": true}`` group; ``__other__`` is reserved and
can never be a real group key); identifiers never reach SQL unquoted.
The response is ``{"groups": [{key, label, value}], total}`` where
``total`` is the overall measure across every filtered row.

Amounts are never added up across currencies (issue #539). When ``field`` is an
amount whose metadata names its currency, there is one group per key and
currency, each with its ``currency``; ``limit`` still counts keys. ``totals`` has
the measure per currency, the most used one first, and ``total`` is ``null`` as
soon as there are two.

Link groups resolve to the target's display label (its title field, else
``name``) only for rows the caller may read: without a read grant on
the target there are no labels, and rows hidden by the target's record
rules keep their raw id key — the same visibility path as ``links.py``.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.custom_values import custom_value_sql
from erp_core.engine import EngineHandle
from erp_core.filters import FieldType
from erp_core.sdk.query import OTHER_KEY, AmountCurrency
from erp_core.time_zones import current_zone

from erp_api.resource.common import (
    _FILTERABLE_TYPES,
    _check_identifier,
    _offset_placeholders,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
)
from erp_api.resource.currencies import amount_currency, places_sql
from erp_api.resource.filters import _compile_list_filter

_AGGREGATE_LIMIT_DEFAULT = 10
_AGGREGATE_LIMIT_MAX = 50
#: More are a mistake in the data, and an answer without a bound.
_MOST_CURRENCIES = 100

_MEASURES: frozenset[str] = frozenset({"count", "sum", "avg", "min", "max"})

_BUCKETS: frozenset[str] = frozenset({"day", "week", "month", "year"})

#: Fields one may group by (entity fields only: standard columns such as
#: ``docstatus`` stay out so the surface matches the documented contract).
_GROUPABLE_TYPES: frozenset[str] = frozenset({"select", "check", "link", "date", "datetime"})

#: Fields one may reduce with sum/avg/min/max.
_NUMERIC_TYPES: frozenset[str] = frozenset({"int", "decimal", "currency", "percent", "quantity"})


def _field_expression(*, name: str, storage: str, fieldtype: FieldType) -> str:
    """SQL text for one entity field's value (identifiers quoted).

    A custom value has type ``fieldtype``; the statement binds the tenant to ``$1``.
    """
    if storage == "custom":
        key = _check_identifier("custom key", name)
        return custom_value_sql(key, fieldtype, tenant="$1")
    column = _check_identifier("column", name)
    return f'"{column}"'


def _bucket_expression(expr: str, fieldtype: str, bucket: str) -> str:
    """When the day, week, month or year of ``expr`` begins, as a ``timestamp``.

    A point in time belongs to the day it is on the caller's clock; a date stays
    the day it is. The driver stores ``0001-01-01`` and ``9999-12-31`` (often
    "until further notice") as ``-infinity`` and ``infinity``, which belong to no
    bucket: they and what lies beyond them count as those days.
    """
    unit = _check_identifier("bucket", bucket)
    zone = current_zone().key
    if re.fullmatch(r"[A-Za-z0-9_+/-]+", zone) is None:  # pragma: no cover - known names only
        raise errors.IntegrationError("Unusable time zone name")
    day = f"({expr})::timestamp" if fieldtype == "date" else f"({expr}) AT TIME ZONE '{zone}'"
    first, last = "TIMESTAMP '0001-01-01'", "TIMESTAMP '9999-12-31'"
    return (
        f"date_trunc('{unit}', CASE WHEN {day} >= {last} THEN {last}"
        f" WHEN {day} < {first} THEN {first} ELSE {day} END)"
    )


def _resolve_group_field(
    *,
    entity_key: str,
    spec: Any,
    readable: set[str],
    group_by: str,
    bucket: str | None,
) -> tuple[str, str, bool]:
    """Validate ``group_by`` and return ``(expression, type, is_date)``."""
    field_type = spec.field_types.get(group_by)
    if field_type is None or field_type not in _GROUPABLE_TYPES or group_by not in readable:
        raise errors.ValidationError(
            f"Invalid group_by {group_by!r}: must be a readable select, check, link,"
            " date or datetime field",
            field_errors=[
                {
                    "field": "group_by",
                    "message": "must be a readable select, check, link, date or datetime field",
                }
            ],
        )
    if group_by in spec.selectable:
        storage = "column"
    elif group_by in spec.custom_fields:
        storage = "custom"
    else:  # pragma: no cover - metadata the write spec cannot store
        raise errors.ValidationError(
            f"Invalid group_by {group_by!r}: must be a readable select, check, link,"
            " date or datetime field",
            field_errors=[
                {
                    "field": "group_by",
                    "message": "must be a readable select, check, link, date or datetime field",
                }
            ],
        )
    is_date = field_type in ("date", "datetime")
    raw = _field_expression(
        name=group_by,
        storage=storage,
        fieldtype=_FILTERABLE_TYPES[field_type],
    )
    if is_date:
        chosen = bucket or "month"
        if chosen not in _BUCKETS:
            raise errors.ValidationError(
                f"Invalid bucket {bucket!r}: must be one of day, week, month, year",
                field_errors=[
                    {"field": "bucket", "message": "must be one of day, week, month, year"}
                ],
            )
        if storage == "custom" and field_type == "date":
            # As stored: the first and the last day are days there already.
            day = custom_value_sql(group_by, "date", tenant="$1", as_days=True)
            return f"date_trunc('{chosen}', {day}::timestamp)", chosen, True
        return _bucket_expression(raw, field_type, chosen), chosen, True
    if bucket is not None and bucket not in _BUCKETS:
        raise errors.ValidationError(
            f"Invalid bucket {bucket!r}: must be one of day, week, month, year",
            field_errors=[{"field": "bucket", "message": "must be one of day, week, month, year"}],
        )
    if field_type in ("check", "link"):
        return f"({raw})::text", field_type, False
    return raw, field_type, False


def _resolve_measure_field(
    *,
    entity_key: str,
    spec: Any,
    readable: set[str],
    measure: str,
    field: str | None,
) -> tuple[str, str] | None:
    """Validate ``measure``/``field``; ``None`` means ``count``."""
    if measure not in _MEASURES:
        raise errors.ValidationError(
            f"Invalid measure {measure!r}: must be one of count, sum, avg, min, max",
            field_errors=[
                {"field": "measure", "message": "must be one of count, sum, avg, min, max"}
            ],
        )
    if measure == "count":
        return None
    if not field:
        raise errors.ValidationError(
            f"Invalid field: measure {measure!r} needs a numeric field",
            field_errors=[{"field": "field", "message": f"measure {measure!r} needs a field"}],
        )
    field_type = spec.field_types.get(field)
    if field_type is None or field_type not in _NUMERIC_TYPES or field not in readable:
        raise errors.ValidationError(
            f"Invalid field {field!r}: must be a readable numeric field",
            field_errors=[{"field": "field", "message": "must be a readable numeric field"}],
        )
    if field in spec.selectable:
        storage = "column"
    elif field in spec.custom_fields:
        storage = "custom"
    else:  # pragma: no cover - metadata the write spec cannot store
        raise errors.ValidationError(
            f"Invalid field {field!r}: must be a readable numeric field",
            field_errors=[{"field": "field", "message": "must be a readable numeric field"}],
        )
    value_type = _FILTERABLE_TYPES[field_type]
    return _field_expression(name=field, storage=storage, fieldtype=value_type), field_type


def _aggregate_sql(measure: str, value_expr: str | None) -> tuple[str, str, str | None]:
    """``(group SELECT, total SELECT, HAVING)`` for one measure."""
    if measure == "count" or value_expr is None:
        return "COUNT(*)", "COUNT(*)", None
    numeric = f"({value_expr})::numeric"
    if measure == "sum":
        return (
            f"COALESCE(SUM({numeric}), 0)",
            f"COALESCE(SUM({numeric}), 0)",
            None,
        )
    agg = f"{measure.upper()}({numeric})"
    return agg, agg, f"{agg} IS NOT NULL"


def _number(value: Any) -> int | float:
    if value is None:
        raise errors.IntegrationError("Aggregate returned NULL for a non-empty group")
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _date_label(start: datetime, bucket: str) -> tuple[str, str]:
    key = start.date().isoformat()
    if bucket == "day":
        return key, key
    if bucket == "week":
        return key, f"Week of {key}"
    if bucket == "month":
        return key, start.strftime("%b %Y")
    return key, start.strftime("%Y")


def _date_groups(*, rows: list[Any], bucket: str) -> list[dict[str, Any]]:
    """Chronological date groups: oldest bucket first, NULL bucket last."""
    dated: list[tuple[datetime, int | float]] = []
    null_value: int | float | None = None
    for row in rows:
        raw = row["gkey"]
        value = _number(row["gval"])
        if raw is None:
            null_value = value
        elif isinstance(raw, datetime):
            dated.append((raw, value))
        else:  # pragma: no cover - date_trunc always yields a timestamp
            raise errors.IntegrationError("Date bucket did not return a timestamp")
    dated.sort(key=lambda item: item[0])
    groups: list[dict[str, Any]] = [
        {"key": key, "label": label, "value": value}
        for start, value in dated
        for key, label in [_date_label(start, bucket)]
    ]
    if null_value is not None:
        groups.append({"key": None, "label": "Not set", "value": null_value})
    return groups


def _text_label(*, field_type: str, key: str | None, link_names: dict[str, str]) -> str:
    if key is None:
        return "Not set"
    if field_type == "check":
        return "Yes" if key == "true" else "No" if key == "false" else key
    if field_type == "link":
        return link_names.get(key, key)
    return key


async def _link_labels(
    engine: EngineHandle,
    *,
    target_key: str,
    keys: list[str],
) -> dict[str, str]:
    """Display labels for link group keys the caller may read.

        Mirrors the link-visibility path in ``links.py``: without a read
    grant on the target there are no labels, and rows hidden by the
    target's record rules stay out, so both fall back to the raw key.
    The label column follows the search endpoint (``read.py``): the
    target's title field, else ``name`` — never an assumed column.
    """
    from erp_core.metadata.compiler import get_compiled_entity

    from erp_api.models import READABLE_STANDARD_FIELDS

    wanted = [key for key in dict.fromkeys(keys) if key is not None and _is_uuid(key)]
    if not wanted:
        return {}
    try:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=target_key
        )
    except errors.NotFound:
        return {}
    grants = await _bundle_for(engine, target_key)
    try:
        await _ensure_any_grant(grants, engine=engine, entity_key=target_key, right="read")
    except errors.PermissionDenied:
        return {}
    try:
        target_bundle, _ = await _read_spec(engine.tx, engine.tenant_id, target_key)
    except errors.NotFound:
        return {}
    spec = target_bundle.spec
    readable = _readable_names(
        grants,
        engine=engine,
        entity_key=target_key,
        spec=spec,
        compiled=target_bundle.entity,
    )
    label_field: str | None = None
    for candidate in (compiled.title_field or "", *compiled.search_fields, "name"):
        if not candidate:
            continue
        if candidate not in READABLE_STANDARD_FIELDS and candidate not in readable:
            continue
        if (
            candidate in spec.custom_fields
            or candidate in spec.column_fields
            or candidate == "name"
        ):
            label_field = candidate
            break
    if label_field is None:  # pragma: no cover - name is always readable
        return {}
    if label_field in spec.custom_fields:
        key = _check_identifier("custom key", label_field)
        label_expr = f"(custom ->> '{key}')"
    else:
        column = _check_identifier("column", label_field)
        label_expr = f'"{column}"'
    clause, extra = await _record_clause(engine, grants, spec, target_key, "read", offset=2)
    query = (
        f"SELECT id::text AS id, {label_expr} AS label FROM {_qualified(target_bundle)}"
        " WHERE tenant_id = $1 AND deleted_at IS NULL AND id = ANY($2)"
    )
    params: list[Any] = [engine.tenant_id, [UUID(key) for key in wanted]]
    if clause is not None:
        params.extend(extra)
        query += f" AND {clause}"
    rows = await engine.tx.connection.fetch(query, *params)
    return {row["id"]: str(row["label"]) for row in rows if row["label"] is not None}


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


async def aggregate_documents(
    engine: EngineHandle,
    entity_key: str,
    *,
    group_by: str,
    measure: str = "count",
    field: str | None = None,
    bucket: str | None = None,
    limit: int = _AGGREGATE_LIMIT_DEFAULT,
    filters: str | None = None,
) -> dict[str, Any]:
    """Group an entity's visible rows and reduce each group (issue #178)."""
    if not 1 <= limit <= _AGGREGATE_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_AGGREGATE_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 50"}],
        )
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")

    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )
    group_expr, group_type, is_date = _resolve_group_field(
        entity_key=entity_key, spec=spec, readable=readable, group_by=group_by, bucket=bucket
    )
    resolved = _resolve_measure_field(
        entity_key=entity_key, spec=spec, readable=readable, measure=measure, field=field
    )
    value_expr = resolved[0] if resolved is not None else None
    group_select, total_select, having = _aggregate_sql(measure, value_expr)

    params: list[Any] = [engine.tenant_id]
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    filter_sql, filter_params = await _compile_list_filter(
        engine, bundle=bundle, grants=grants, filters=filters
    )
    if filter_sql is not None:
        clauses.append(f"({_offset_placeholders(filter_sql, len(params))})")
        params.extend(filter_params)
    record_clause, record_params = await _record_clause(
        engine, grants, spec, entity_key, "read", offset=len(params)
    )
    if record_clause is not None:
        params.extend(record_params)
        clauses.append(record_clause)
    having = f" HAVING {having}" if having is not None else ""
    where = " AND ".join(clauses)

    currency = None
    if resolved is not None and field is not None:
        currency = await amount_currency(engine, bundle=bundle, grants=grants, name=field)
    if currency is not None and currency.kind == "field":
        return await _by_currency(
            engine,
            bundle,
            currency,
            group_by=group_by,
            group=(group_expr, group_type, is_date),
            reduce=(measure, group_select, having),
            where=where,
            params=params,
            limit=limit,
        )

    if is_date:
        # Time axis: newest buckets first, keep the most recent ``limit``
        # (oldest-first for the cards), and never fold into an Other
        # point. The NULL bucket, if any, sorts last and drops first.
        rows = await engine.tx.connection.fetch(
            f"SELECT {group_expr} AS gkey, {group_select} AS gval FROM {_qualified(bundle)}"
            f" WHERE {where} GROUP BY 1{having} ORDER BY 1 DESC NULLS LAST"
            f" LIMIT ${len(params) + 1}",
            *params,
            limit + 1,
        )
    else:
        rows = await engine.tx.connection.fetch(
            f"SELECT {group_expr} AS gkey, {group_select} AS gval FROM {_qualified(bundle)}"
            f" WHERE {where} GROUP BY 1{having} ORDER BY 2 DESC, 1 ASC NULLS LAST"
            f" LIMIT ${len(params) + 1}",
            *params,
            limit + 1,
        )

    overflow = len(rows) > limit
    page = rows[:limit]

    total_row = await engine.tx.connection.fetchrow(
        f"SELECT {total_select} AS total FROM {_qualified(bundle)} WHERE {where}", *params
    )
    total_raw = total_row["total"] if total_row is not None else None
    total: int | float = _number(total_raw) if total_raw is not None else 0

    if measure == "count" and total_raw is None:  # pragma: no cover - COUNT always yields a row
        total = 0

    if is_date:
        return {
            "groups": _date_groups(rows=page, bucket=bucket or "month"),
            "total": total,
        }

    other_value: int | float | None = None
    if overflow:
        top_keys = [row["gkey"] for row in page]
        non_null = [key for key in top_keys if key is not None]
        params2 = [*params, non_null]
        null_guard = "" if any(key is None for key in top_keys) else f" OR {group_expr} IS NULL"
        other_rows = await engine.tx.connection.fetch(
            f"SELECT {group_select} AS gval FROM {_qualified(bundle)}"
            f" WHERE {where} AND (NOT ({group_expr} = ANY(${len(params2)})){null_guard})",
            *params2,
        )
        if other_rows and other_rows[0]["gval"] is not None:
            other_value = _number(other_rows[0]["gval"])

    link_names = await _group_names(engine, bundle, group_by, group_type, page)

    groups: list[dict[str, Any]] = []
    for row in page:
        raw = row["gkey"]
        text_key: str | None = None if raw is None else str(raw)
        groups.append(
            {
                "key": text_key,
                "label": _text_label(field_type=group_type, key=text_key, link_names=link_names),
                "value": _number(row["gval"]),
            }
        )
    if overflow and other_value is not None:
        groups.append({"key": OTHER_KEY, "label": "Other", "value": other_value, "other": True})
    return {"groups": groups, "total": total}


async def _group_names(
    engine: EngineHandle, bundle: CompiledRequest, group_by: str, group_type: str, rows: list[Any]
) -> dict[str, str]:
    """The names of the linked documents that ``rows`` are grouped by."""
    target = next((item.target for item in bundle.entity.fields if item.name == group_by), None)
    if group_type != "link" or target is None:
        return {}
    keys = [str(row["gkey"]) for row in rows if row["gkey"] is not None]
    return await _link_labels(engine, target_key=target, keys=keys)


async def _by_currency(
    engine: EngineHandle,
    bundle: CompiledRequest,
    currency: AmountCurrency,
    *,
    group_by: str,
    group: tuple[str, str, bool],
    reduce: tuple[str, str, str],
    where: str,
    params: list[Any],
    limit: int,
) -> dict[str, Any]:
    """The groups of an amount, each with one value per currency."""
    group_expr, group_type, is_date = group
    measure, group_select, having = reduce
    ccy = _offset_placeholders(currency.sql, len(params))
    params = [*params, *currency.params]
    mark = f"${len(params) + 1}"
    table = _qualified(bundle)
    fetch = engine.tx.connection.fetch

    found = await fetch(
        f"SELECT {ccy} AS ccy, COUNT(*) AS records, {group_select} AS gval FROM {table}"
        f" WHERE {where} GROUP BY 1 LIMIT {mark}",
        *params,
        _MOST_CURRENCIES + 1,
    )
    if len(found) > _MOST_CURRENCIES:
        raise errors.ValidationError(
            f"More than {_MOST_CURRENCIES} currencies: filter the documents",
            field_errors=[{"field": "field", "message": "amounts in too many currencies"}],
        )
    # Amounts in two currencies have no order, so the number of documents gives it.
    found.sort(key=lambda row: (row["ccy"] is None, -row["records"], row["ccy"]))
    order = {row["ccy"]: index for index, row in enumerate(found)}
    totals = [
        {"currency": row["ccy"], "value": _number(row["gval"])}
        for row in found
        if row["gval"] is not None
    ]

    lines = (
        f"SELECT {group_expr} AS gkey, {ccy} AS ccy, {group_select} AS v0 FROM {table}"
        f" WHERE {where} GROUP BY 1, 2{having}"
    )
    placed = places_sql(lines, by_date=is_date, measure=measure, split=True)
    rows = await fetch(
        f"SELECT gkey, ccy, v0 AS gval, place FROM ({placed}) AS placed"
        f" WHERE place <= {mark} ORDER BY place",
        *params,
        limit + 1,
    )
    if is_date:
        # The group without a date is first in the places; here it is the first to go.
        dated = {row["place"] for row in rows if row["gkey"] is not None}
        newest = set(sorted(dated)[:limit])
        page = [
            row
            for row in rows
            if (len(dated) < limit if row["gkey"] is None else row["place"] in newest)
        ]
        page.sort(key=lambda row: (row["gkey"] is None, row["gkey"], order.get(row["ccy"], 0)))
    else:
        page = [row for row in rows if row["place"] <= limit]
        page.sort(key=lambda row: (row["place"], order.get(row["ccy"], 0)))

    names = await _group_names(engine, bundle, group_by, group_type, page)
    groups: list[dict[str, Any]] = []
    for row in page:
        key: str | None = None if row["gkey"] is None else str(row["gkey"])
        if is_date and row["gkey"] is not None:
            key, label = _date_label(row["gkey"], group_type)
        else:
            label = _text_label(field_type=group_type, key=key, link_names=names)
        groups.append(
            {"key": key, "label": label, "currency": row["ccy"], "value": _number(row["gval"])}
        )
    if not is_date and len(rows) > len(page):
        known = {row["gkey"] for row in page}
        unset = "" if None in known else f" OR {group_expr} IS NULL"
        rest = await fetch(
            f"SELECT {ccy} AS ccy, {group_select} AS gval FROM {table}"
            f" WHERE {where} AND (NOT ({group_expr} = ANY({mark})){unset})"
            f" GROUP BY 1{having}",
            *params,
            [key for key in known if key is not None],
        )
        rest.sort(key=lambda row: order.get(row["ccy"], 0))
        groups.extend(
            {
                "key": OTHER_KEY,
                "label": "Other",
                "currency": row["ccy"],
                "value": _number(row["gval"]),
                "other": True,
            }
            for row in rest
        )
    total = totals[0]["value"] if len(totals) == 1 else (None if totals else 0)
    return {"groups": groups, "total": total, "totals": totals}
