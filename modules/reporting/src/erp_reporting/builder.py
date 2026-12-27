"""No-code report builder (issue #53, ARCHITECTURE.md §18).

A builder definition names an entity plus the table a power user would
build by hand: ``fields`` (including single-level dot-path link fields
such as ``customer.customer_name``), ``filters`` (the existing filter
DSL, tree filters included), an optional ``group_by`` with ``measures``
(count, sum, avg, min, max), ``sort`` and ``limit``.

Execution compiles through the SAME engine path as the generic list and
aggregate endpoints via the module SDK's query blocks (``erp_core.sdk.query``):
metadata resolution (``read_spec``), the read grant gate
(``ensure_any_grant``), the filter compiler (``compile_list_filter``),
the record-rule predicate (``record_clause``), the values of linked
documents (``resolve_link_column``), readable-field projection
(``readable_names``/``strip_unreadable``) and the aggregate field
resolvers. No raw SQL anywhere: field names are identifiers from
compiled metadata, values travel as bound parameters. Bounds are
server-side: at most ``BUILDER_MAX_ROWS`` table rows, ``BUILDER_MAX_GROUPS``
groups, ``BUILDER_MAX_MEASURES`` measures, and a ``BUILDER_TIMEOUT_MS``
statement timeout per run.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from erp_core import errors
from erp_core.sdk import EngineHandle, ensure_any_grant, permission_bundle
from erp_core.sdk.query import (
    OTHER_KEY,
    aggregate_sql,
    check_identifier,
    compile_list_filter,
    date_groups,
    link_labels,
    offset_placeholders,
    qualified,
    read_spec,
    readable_names,
    readable_standard_fields,
    record_clause,
    resolve_group_field,
    resolve_link_column,
    resolve_measure_field,
    resolve_sort,
    row_to_document,
    strip_unreadable,
    text_label,
)

from erp_reporting.query_reports import _jsonable

__all__ = [
    "BUILDER_MAX_GROUPS",
    "BUILDER_MAX_MEASURES",
    "BUILDER_MAX_ROWS",
    "BUILDER_TIMEOUT_MS",
    "run_builder",
    "validate_builder_definition",
]

#: Hard bounds for every builder run (server-side, §18 performance).
BUILDER_MAX_ROWS = 1000
BUILDER_MAX_GROUPS = 50
BUILDER_MAX_MEASURES = 5
BUILDER_TIMEOUT_MS = 10_000

_MEASURES: frozenset[str] = frozenset({"count", "sum", "avg", "min", "max"})


#: What every statement here calls the entity's table. Statements spell it out
#: for the CI tenant-SQL guard; conditions take it from the read spec.
_BASE = "_base"


def _definition_error(message: str, field: str = "definition") -> errors.ValidationError:
    return errors.ValidationError(message, field_errors=[{"field": field, "message": message}])


def validate_builder_definition(definition: Any) -> dict[str, Any]:
    """Validate a builder definition object (400 with a field error)."""
    if not isinstance(definition, dict):
        raise _definition_error("Report definition must be an object")
    fields = definition.get("fields", [])
    if not isinstance(fields, list) or not fields or len(fields) > 100:
        raise _definition_error("Report definition needs 1..100 'fields'")
    for name in fields:
        if not isinstance(name, str) or not name or len(name) > 300:
            raise _definition_error(f"Invalid field {name!r}: must be a non-empty name")
        if name.count(".") > 1:
            raise _definition_error(
                f"Invalid field {name!r}: at most one dot-path level is supported"
            )
    filters = definition.get("filters")
    if filters is not None and not isinstance(filters, dict):
        raise _definition_error("Report definition 'filters' must be an object")
    group_by = definition.get("group_by")
    if group_by is not None and (not isinstance(group_by, str) or not group_by):
        raise _definition_error("Report definition 'group_by' must be a field name")
    bucket = definition.get("bucket")
    if bucket is not None and bucket not in ("day", "week", "month", "year"):
        raise _definition_error("Report definition 'bucket' must be day, week, month or year")
    measures = definition.get("measures", [])
    if not isinstance(measures, list) or len(measures) > BUILDER_MAX_MEASURES:
        raise _definition_error(
            f"Report definition 'measures' must be a list of at most {BUILDER_MAX_MEASURES}"
        )
    for item in measures:
        if not isinstance(item, dict):
            raise _definition_error("Report definition measures must be objects")
        if item.get("measure") not in _MEASURES:
            raise _definition_error(
                f"Invalid measure {item.get('measure')!r}: use count, sum, avg, min or max",
                field="measures",
            )
    if measures and group_by is None:
        raise _definition_error("Report definition 'measures' need a 'group_by'")
    sort = definition.get("sort")
    if sort is not None and (not isinstance(sort, str) or not sort):
        raise _definition_error("Report definition 'sort' must be a field name")
    limit = definition.get("limit", 200)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise _definition_error("Report definition 'limit' must be a positive integer")
    return {
        "fields": list(fields),
        "filters": dict(filters) if filters is not None else None,
        "group_by": group_by,
        "bucket": bucket,
        "measures": [dict(item) for item in measures],
        "sort": sort,
        "limit": min(limit, BUILDER_MAX_ROWS),
    }


async def run_builder(
    engine: EngineHandle, entity_key: str, definition: dict[str, Any]
) -> dict[str, Any]:
    """Run a validated builder definition as the caller (record rules apply)."""
    cleaned = validate_builder_definition(definition)
    await engine.tx.connection.execute(f"SET LOCAL statement_timeout = '{BUILDER_TIMEOUT_MS}ms'")
    if cleaned["group_by"] is not None:
        return await _run_grouped(engine, entity_key, cleaned)
    return await _run_table(engine, entity_key, cleaned)


async def _base_where(
    engine: EngineHandle, *, bundle: Any, grants: Any, entity_key: str, filters: Any
) -> tuple[list[str], list[Any]]:
    """Soft-delete guard, filters DSL and record rules, with the tenant as ``$1``.

    The tenant predicate itself (``"_base".tenant_id = $1``) is spelled
    out in each caller's statement so the CI tenant-SQL guard can prove it.
    """
    params: list[Any] = [engine.tenant_id]
    clauses = [f'"{_BASE}".deleted_at IS NULL']
    filter_sql, filter_params = await compile_list_filter(
        engine,
        bundle=bundle,
        grants=grants,
        filters=json.dumps(filters) if filters is not None else None,
    )
    if filter_sql is not None:
        clauses.append(f"({offset_placeholders(filter_sql, len(params))})")
        params.extend(filter_params)
    clause, record_params = await record_clause(
        engine,
        grants,
        bundle.spec,
        entity_key,
        "read",
        offset=len(params),
        table_alias=bundle.alias,
    )
    if clause is not None:
        params.extend(record_params)
        clauses.append(clause)
    return clauses, params


async def _run_table(
    engine: EngineHandle, entity_key: str, cleaned: dict[str, Any]
) -> dict[str, Any]:
    """Select readable fields for the caller's visible rows (list path)."""
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key, alias=_BASE)
    spec = bundle.spec
    grants = await permission_bundle(engine, entity_key)
    # NOTE: the grant gate runs before field validation (like the list
    # endpoint): callers without any read grant read 403, never a 400
    # that leaks which fields exist.
    await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    readable = readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )

    standard = readable_standard_fields()
    plain = [name for name in cleaned["fields"] if "." not in name]
    dotted = [name for name in cleaned["fields"] if "." in name]
    known = {**dict.fromkeys(standard), **dict.fromkeys(spec.writable)}
    known.update({field.name: None for field in bundle.entity.fields})
    unknown = sorted(name for name in plain if name not in known)
    if unknown:
        raise errors.ValidationError(
            f"Invalid fields {unknown[0]!r}: unknown field",
            field_errors=[
                {"field": name, "message": f"unknown field {name!r}"} for name in unknown
            ],
        )
    unreadable = sorted(name for name in plain if name not in standard and name not in readable)
    if unreadable:
        raise errors.ValidationError(
            f"Invalid fields {unreadable[0]!r}: not readable for your roles",
            field_errors=[
                {"field": name, "message": f"field {name!r} is not readable for your roles"}
                for name in unreadable
            ],
        )
    clauses, params = await _base_where(
        engine, bundle=bundle, grants=grants, entity_key=entity_key, filters=cleaned["filters"]
    )
    column_fields = set(spec.column_fields)
    select_names = [
        "custom",
        *(
            name
            for name in dict.fromkeys(["id", *plain])
            if name != "custom"
            and (
                name in standard
                or name in column_fields
                or (bundle.spec.is_child and name in ("parent", "parenttype", "parentfield"))
            )
        ),
    ]
    select_list = ", ".join(f'"{check_identifier("column", name)}"' for name in select_names)
    linked: dict[str, str] = {}
    for name in dict.fromkeys(dotted):
        alias = f"_c{len(linked)}"
        value_sql, value_params = await resolve_link_column(
            engine, bundle=bundle, grants=grants, name=name
        )
        select_list += f', {offset_placeholders(value_sql, len(params))} AS "{alias}"'
        params.extend(value_params)
        linked[alias] = name

    sort = await resolve_sort(engine, bundle=bundle, grants=grants, order_by=cleaned["sort"])
    order_clause = offset_placeholders(sort.order_sql, len(params))
    params.extend(sort.expr_params)
    params.append(cleaned["limit"] + 1)
    rows = await engine.tx.connection.fetch(
        f'SELECT {select_list} FROM {qualified(bundle)} AS "_base"'
        f""" WHERE "_base".tenant_id = $1 AND {" AND ".join(clauses)}"""
        f" ORDER BY {order_clause}"
        f" LIMIT ${len(params)}",
        *params,
    )
    overflow = len(rows) > cleaned["limit"]
    page = rows[: cleaned["limit"]]
    items = []
    for row in page:
        document = strip_unreadable(row_to_document(dict(row)), readable=readable)
        for alias, name in linked.items():
            document[name] = _jsonable(row[alias])
        items.append({key: _jsonable(value) for key, value in document.items()})
    columns = [{"name": name, "label": name} for name in cleaned["fields"]]
    return {
        "entity": entity_key,
        "columns": columns,
        "rows": items,
        "truncated": overflow,
        "total": len(items),
    }


async def _run_grouped(
    engine: EngineHandle, entity_key: str, cleaned: dict[str, Any]
) -> dict[str, Any]:
    """Group visible rows and reduce each group (aggregate path)."""
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key, alias=_BASE)
    spec = bundle.spec
    grants = await permission_bundle(engine, entity_key)
    await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    readable = readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )
    group_expr, group_type, is_date = resolve_group_field(
        entity_key=entity_key,
        spec=spec,
        readable=readable,
        group_by=str(cleaned["group_by"]),
        bucket=cleaned["bucket"],
    )
    resolved: list[tuple[str, str | None]] = []
    for item in cleaned["measures"] or [{"measure": "count"}]:
        value = resolve_measure_field(
            entity_key=entity_key,
            spec=spec,
            readable=readable,
            measure=str(item.get("measure", "count")),
            field=item.get("field"),
        )
        resolved.append((str(item.get("measure", "count")), value[0] if value else None))
    selects: list[str] = []
    totals: list[str] = []
    having_parts: list[str] = []
    for measure, value_expr in resolved:
        group_select, total_select, having = aggregate_sql(measure, value_expr)
        selects.append(group_select)
        totals.append(total_select)
        if having is not None:
            having_parts.append(having)
    select_list = ", ".join(f"{part} AS v{i}" for i, part in enumerate(selects))
    clauses, params = await _base_where(
        engine, bundle=bundle, grants=grants, entity_key=entity_key, filters=cleaned["filters"]
    )
    having = " AND ".join(having_parts) if having_parts else "TRUE"
    where = " AND ".join(clauses)
    # NOTE: no user input reaches SQL here: the group expression comes
    # from the aggregate resolver (quoted identifiers from metadata) and
    # every value travels as a bound parameter.
    rows = await engine.tx.connection.fetch(
        f'SELECT {group_expr} AS gkey, {select_list} FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}'
        f" GROUP BY 1 HAVING {having} ORDER BY 1 ASC NULLS LAST"
        f" LIMIT ${len(params) + 1}",
        *params,
        BUILDER_MAX_GROUPS + 1,
    )
    overflow = len(rows) > BUILDER_MAX_GROUPS
    kept = rows[:BUILDER_MAX_GROUPS]
    keys = [None if row["gkey"] is None else str(row["gkey"]) for row in kept]
    link_names: dict[str, str] = {}
    if group_type == "link":
        target: str | None = None
        for field in bundle.entity.fields:
            if field.name == cleaned["group_by"]:
                target = field.target
                break
        if target is not None:
            link_names = await link_labels(
                engine, target_key=target, keys=[key for key in keys if key is not None]
            )
    if is_date:
        dated = [{"gkey": row["gkey"], "gval": row["v0"]} for row in kept]
        groups = date_groups(rows=dated, bucket=str(cleaned.get("bucket") or "month"))
        values = [
            [float(row[f"v{i}"]) if row[f"v{i}"] is not None else None for row in kept]
            for i in range(len(resolved))
        ]
        dated_groups = []
        for index, group in enumerate(groups):
            dated_groups.append(
                {
                    **group,
                    "values": [
                        values[i][index] if index < len(values[i]) else None
                        for i in range(len(resolved))
                    ],
                }
            )
        groups = dated_groups
    else:
        groups = []
        for row in kept:
            key = None if row["gkey"] is None else str(row["gkey"])
            groups.append(
                {
                    "key": key,
                    "label": text_label(field_type=str(group_type), key=key, link_names=link_names),
                    "value": _number_or_none(row["v0"]),
                    "values": [_number_or_none(row[f"v{i}"]) for i in range(len(resolved))],
                }
            )
        if overflow:
            groups.append(
                {
                    "key": OTHER_KEY,
                    "label": "Other",
                    "value": None,
                    "values": [None for _ in resolved],
                    "other": True,
                }
            )
    total_rows = await engine.tx.connection.fetchval(
        f'SELECT COUNT(*) FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}',
        *params,
    )
    measures = [
        {
            "measure": measure,
            "field": cleaned["measures"][i].get("field") if cleaned["measures"] else None,
        }
        for i, (measure, _) in enumerate(resolved)
    ]
    return {
        "entity": entity_key,
        "group_by": cleaned["group_by"],
        "measures": measures,
        "groups": groups,
        **_as_table(str(cleaned["group_by"]), measures, groups),
        "truncated": overflow,
        "total_rows": int(total_rows or 0),
    }


def _as_table(
    group_by: str, measures: list[dict[str, Any]], groups: list[dict[str, Any]]
) -> dict[str, Any]:
    """The groups as ``columns`` and ``rows``, the shape of every other report.

    Files are written from it. A measure is called as on the screen (``sum(total)``).
    """
    names = [group_by]
    for item in measures:
        name = f"{item['measure']}({item['field']})" if item["field"] else str(item["measure"])
        while name in names:  # A field may be called ``count``, a measure be asked for twice.
            name += "_"
        names.append(name)
    return {
        "columns": [{"name": name, "label": name} for name in names],
        "rows": [
            dict(zip(names, [group["label"], *map(_plain, group["values"])], strict=True))
            for group in groups
        ],
    }


def _plain(value: float | None) -> int | float | None:
    """``3`` instead of ``3.0``, as a browser shows it."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _number_or_none(value: Any) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return float(value)
    return float(value)
