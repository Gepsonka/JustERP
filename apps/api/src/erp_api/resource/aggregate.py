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
list endpoint. At most 50 groups come back (``limit`` capped, the rest
folded into a single ``other`` group); identifiers never reach SQL
unquoted. The response is ``{"groups": [{key, label, value}], total}``
where ``total`` is the overall measure across every filtered row.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from erp_core import errors

from erp_api.resource.common import _check_identifier, _offset_placeholders
from erp_api.resource.compiled import (
    EngineHandle,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
)
from erp_api.resource.filters import _compile_list_filter

_AGGREGATE_LIMIT_DEFAULT = 10
_AGGREGATE_LIMIT_MAX = 50

_MEASURES: frozenset[str] = frozenset({"count", "sum", "avg", "min", "max"})

_BUCKETS: frozenset[str] = frozenset({"day", "week", "month", "year"})

#: Fields one may group by (entity fields only: standard columns such as
#: ``docstatus`` stay out so the surface matches the documented contract).
_GROUPABLE_TYPES: frozenset[str] = frozenset({"select", "check", "link", "date", "datetime"})

#: Fields one may reduce with sum/avg/min/max.
_NUMERIC_TYPES: frozenset[str] = frozenset({"int", "decimal", "currency", "percent", "quantity"})


def _field_expression(*, name: str, storage: str) -> str:
    """SQL text for one entity field's raw value (identifiers quoted)."""
    if storage == "custom":
        key = _check_identifier("custom key", name)
        return f"(custom ->> '{key}')"
    column = _check_identifier("column", name)
    return f'"{column}"'


def _bucket_expression(expr: str, bucket: str) -> str:
    unit = _check_identifier("bucket", bucket)
    return f"date_trunc('{unit}', ({expr})::timestamptz)"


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
    if group_by in spec.custom_fields:
        storage = "custom"
    elif group_by in spec.column_fields:
        storage = "column"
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
    raw = _field_expression(name=group_by, storage=storage)
    if field_type in ("date", "datetime"):
        chosen = bucket or "month"
        if chosen not in _BUCKETS:
            raise errors.ValidationError(
                f"Invalid bucket {bucket!r}: must be one of day, week, month, year",
                field_errors=[
                    {"field": "bucket", "message": "must be one of day, week, month, year"}
                ],
            )
        return _bucket_expression(raw, chosen), chosen, True
    if bucket is not None and bucket not in _BUCKETS:
        raise errors.ValidationError(
            f"Invalid bucket {bucket!r}: must be one of day, week, month, year",
            field_errors=[{"field": "bucket", "message": "must be one of day, week, month, year"}],
        )
    if field_type == "check" and storage == "column":
        return f"({raw})::text", field_type, False
    if field_type == "link" and storage == "column":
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
    if field in spec.custom_fields:
        storage = "custom"
    elif field in spec.column_fields:
        storage = "column"
    else:  # pragma: no cover - metadata the write spec cannot store
        raise errors.ValidationError(
            f"Invalid field {field!r}: must be a readable numeric field",
            field_errors=[{"field": "field", "message": "must be a readable numeric field"}],
        )
    return _field_expression(name=field, storage=storage), field_type


def _aggregate_sql(measure: str, value_expr: str | None) -> tuple[str, str]:
    """``(group SELECT list, total SELECT list)`` for one measure."""
    if measure == "count" or value_expr is None:
        return "COUNT(*)", "COUNT(*)"
    numeric = f"({value_expr})::numeric"
    return (
        f"{measure.upper()}({numeric})",
        f"{measure.upper()}({numeric})",
    )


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
    """Best-effort target names for link group keys (key fallback)."""
    from erp_core.metadata.compiler import get_compiled_entity

    wanted = {key for key in keys if key is not None}
    if not wanted:
        return {}
    try:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=target_key
        )
    except errors.NotFound:
        return {}
    from erp_api.resource.common import _split_table

    try:
        schema, table = _split_table(compiled.table)
    except errors.IntegrationError:
        return {}
    rows = await engine.tx.connection.fetch(
        f'SELECT id::text AS id, name FROM "{schema}"."{table}"'
        " WHERE tenant_id = $1 AND deleted_at IS NULL AND id = ANY($2)",
        engine.tenant_id,
        [UUID(key) for key in wanted if _is_uuid(key)],
    )
    return {row["id"]: row["name"] for row in rows}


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
    _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")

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
    group_select, total_select = _aggregate_sql(measure, value_expr)

    params: list[Any] = [engine.tenant_id]
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    filter_sql, filter_params = await _compile_list_filter(
        engine, bundle=bundle, grants=grants, filters=filters
    )
    if filter_sql is not None:
        clauses.append(f"({_offset_placeholders(filter_sql, len(params))})")
        params.extend(filter_params)
    record_clause, record_params = _record_clause(
        engine, grants, spec, entity_key, "read", offset=len(params)
    )
    if record_clause is not None:
        params.extend(record_params)
        clauses.append(record_clause)
    where = " AND ".join(clauses)

    rows = await engine.tx.connection.fetch(
        f"SELECT {group_expr} AS gkey, {group_select} AS gval FROM {_qualified(bundle)}"
        f" WHERE {where} GROUP BY 1 ORDER BY 2 DESC, 1 ASC NULLS LAST LIMIT ${len(params) + 1}",
        *params,
        limit + 1,
    )

    overflow = len(rows) > limit
    page = rows[:limit]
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

    total_row = await engine.tx.connection.fetchrow(
        f"SELECT {total_select} AS total FROM {_qualified(bundle)} WHERE {where}", *params
    )
    total_raw = total_row["total"] if total_row is not None else None
    total: int | float = _number(total_raw) if total_raw is not None else 0

    if measure == "count" and total_raw is None:  # pragma: no cover - COUNT always yields a row
        total = 0

    link_names: dict[str, str] = {}
    if group_type == "link":
        target_key: str | None = None
        for item in bundle.entity.fields:
            if item.name == group_by:
                target_key = item.target
                break
        if target_key is not None:
            link_names = await _link_labels(
                engine,
                target_key=target_key,
                keys=[str(row["gkey"]) for row in page if row["gkey"] is not None],
            )

    groups: list[dict[str, Any]] = []
    bucket_name = bucket or "month"
    for row in page:
        raw = row["gkey"]
        value = _number(row["gval"])
        if is_date and isinstance(raw, datetime):
            key, label = _date_label(raw, bucket_name)
            groups.append({"key": key, "label": label, "value": value})
        elif is_date:  # pragma: no cover - date_trunc always yields timestamptz
            raise errors.IntegrationError("Date bucket did not return a timestamp")
        else:
            text_key: str | None = None if raw is None else str(raw)
            groups.append(
                {
                    "key": text_key,
                    "label": _text_label(
                        field_type=group_type, key=text_key, link_names=link_names
                    ),
                    "value": value,
                }
            )
    if overflow and other_value is not None:
        groups.append({"key": "other", "label": "Other", "value": other_value})
    return {"groups": groups, "total": total}
