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
the record-rule predicate (``record_clause``), readable-field projection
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
    resolve_measure_field,
    resolve_sort,
    row_to_document,
    split_table,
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
    clauses = ["deleted_at IS NULL"]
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
        engine, grants, bundle.spec, entity_key, "read", offset=len(params)
    )
    if clause is not None:
        params.extend(record_params)
        clauses.append(clause)
    return clauses, params


async def _run_table(
    engine: EngineHandle, entity_key: str, cleaned: dict[str, Any]
) -> dict[str, Any]:
    """Select readable fields for the caller's visible rows (list path)."""
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    grants = await permission_bundle(engine, entity_key)
    # NOTE: the grant gate runs before field validation (like the list
    # endpoint): callers without any read grant read 403, never a 400
    # that leaks which fields exist.
    await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    if engine.account is not None:
        # People read reports with their right to read; a scope names it on its own.
        await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="report")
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
    joins, join_params = await _dot_joins(
        engine, bundle=bundle, names=dotted, readable=readable, base_params=len(params)
    )
    params.extend(join_params)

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
    for alias, expr in joins.selects.items():
        select_list += f", {expr} AS {alias}"

    # NOTE: the base table is aliased so dot-path subqueries correlate
    # to the outer row; unqualified base predicates stay unambiguous
    # because no join adds a second table to the FROM clause.
    sort = await resolve_sort(engine, bundle=bundle, grants=grants, order_by=cleaned["sort"])
    if sort.is_dot:
        select_list += f', ({offset_placeholders(sort.expr_sql, len(params))}) AS "__sort"'
        params.extend(sort.expr_params)
        ordered = offset_placeholders(sort.expr_sql, len(params))
        params.extend(sort.expr_params)
        order_clause = (
            f'{ordered} {"DESC" if sort.direction == "desc" else "ASC"} NULLS LAST, "id" ASC'
        )
    else:
        order_clause = (
            f'"{sort.column}" {"DESC" if sort.direction == "desc" else "ASC"} NULLS LAST, "id" ASC'
        )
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
        for alias, name in joins.aliases.items():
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


class _DotJoins:
    """Scalar subqueries for single-level dot-path link fields.

    Each ``link.leaf`` becomes ``(SELECT leaf FROM target WHERE
    id = base.link AND tenant + record rules)`` — the same correlated
    scalar-subquery shape the list endpoint uses for dot-path sorts.
    A FROM join would force every base predicate to be table-qualified
    (and breaks self-joins outright); subqueries keep the base query
    untouched. Rows hidden by the target's record rules come back
    NULL, exactly as if the caller could not read them.
    """

    def __init__(self) -> None:
        self.selects: dict[str, str] = {}
        self.aliases: dict[str, str] = {}


async def _dot_joins(
    engine: EngineHandle,
    *,
    bundle: Any,
    names: list[str],
    readable: set[str],
    base_params: int,
) -> tuple[_DotJoins, list[Any]]:
    """Build scalar subqueries for ``link.leaf`` fields the caller may read.

    Each subquery carries the tenant guard, the soft-delete guard and
    the target's record-rule predicate: rows hidden by the target's
    record rules come back NULL, exactly as if the caller could not
    read them. A link whose target the caller may not read at all
    falls back to the raw link id, mirroring the aggregate
    link-label path.

    ``base_params`` is the number of bound parameters already in the
    query: the target record predicate is offset past them and its
    values are returned for the caller to append in the same order.
    """
    from erp_core.metadata.compiler import get_compiled_entity

    result = _DotJoins()
    extra: list[Any] = []
    by_link: dict[str, list[str]] = {}
    for name in names:
        link, _, leaf = name.partition(".")
        by_link.setdefault(link, []).append(leaf)
    fields_by_name = {field.name: field for field in bundle.entity.fields}
    for link, leaves in by_link.items():
        base = fields_by_name.get(link)
        if (
            base is None
            or base.type != "link"
            or base.target is None
            or link not in readable
            or link not in bundle.spec.column_fields
        ):
            raise errors.ValidationError(
                f"Invalid field {link!r}: not a readable link field",
                field_errors=[{"field": link, "message": f"field {link!r} is not a readable link"}],
            )
        target_key = base.target
        try:
            target_compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=engine.tenant_id, entity_key=target_key
            )
            target_bundle, _ = await read_spec(engine.tx, engine.tenant_id, target_key)
        except errors.NotFound:
            raise errors.ValidationError(
                f"Invalid field {link!r}: unknown link target",
                field_errors=[{"field": link, "message": "unknown link target"}],
            ) from None
        target_grants = await permission_bundle(engine, target_key)
        try:
            await ensure_any_grant(
                target_grants, engine=engine, entity_key=target_key, right="read"
            )
            target_readable = readable_names(
                target_grants,
                engine=engine,
                entity_key=target_key,
                spec=target_bundle.spec,
                compiled=target_bundle.entity,
            )
        except errors.PermissionDenied:
            target_readable = set()
        target_fields = {field.name: field for field in target_compiled.fields}
        link_column = check_identifier("column", link)
        schema, table = split_table(target_compiled.table)
        # NOTE: the base table is aliased ``_base`` by the caller, so
        # the correlated reference binds to the outer row even for
        # self-joins (a bare table name would bind to the inner scan).
        where = f'"id" = "_base"."{link_column}" AND "deleted_at" IS NULL'
        target_clause, target_extra = await record_clause(
            engine,
            target_grants,
            target_bundle.spec,
            target_key,
            "read",
            offset=base_params + len(extra),
        )
        if target_clause is not None and target_readable:
            where += f" AND {target_clause}"
            extra.extend(target_extra)
        for leaf in leaves:
            full = f"{link}.{leaf}"
            target_field = target_fields.get(leaf)
            if (
                target_field is None
                or leaf not in target_readable
                or (
                    leaf not in target_bundle.spec.column_fields
                    and leaf not in target_bundle.spec.custom_fields
                )
            ):
                raise errors.ValidationError(
                    f"Invalid field {full!r}: not readable for your roles",
                    field_errors=[
                        {
                            "field": full,
                            "message": f"field {full!r} is not readable for your roles",
                        }
                    ],
                )
            select_alias = f'"_c{len(result.selects)}"'
            if leaf in target_bundle.spec.custom_fields:
                key = check_identifier("custom key", leaf)
                leaf_expr = f"(custom ->> '{key}')"
            else:
                column = check_identifier("column", leaf)
                leaf_expr = f'"{column}"'
            subquery = (
                f'SELECT {leaf_expr} FROM "{schema}"."{table}" AS "_t"'
                f' WHERE "_t"."tenant_id" = $1 AND {where}'
            )
            result.selects[select_alias] = f"({subquery})"
            result.aliases[select_alias.strip('"')] = full
    return result, extra


async def _run_grouped(
    engine: EngineHandle, entity_key: str, cleaned: dict[str, Any]
) -> dict[str, Any]:
    """Group visible rows and reduce each group (aggregate path)."""
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    grants = await permission_bundle(engine, entity_key)
    await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    if engine.account is not None:
        # People read reports with their right to read; a scope names it on its own.
        await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="report")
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
    return {
        "entity": entity_key,
        "group_by": cleaned["group_by"],
        "measures": [
            {
                "measure": measure,
                "field": cleaned["measures"][i].get("field") if cleaned["measures"] else None,
            }
            for i, (measure, _) in enumerate(resolved)
        ],
        "groups": groups,
        "truncated": overflow,
        "total_rows": int(total_rows or 0),
    }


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
