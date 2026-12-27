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
server-side: ``SCREEN`` or ``FILE`` say how many rows and groups, and there are
at most ``BUILDER_MAX_MEASURES`` measures and a ``BUILDER_TIMEOUT_MS`` statement
timeout per run. Amounts stay ``Decimal``: who shows or writes them makes text
of them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from erp_core import errors
from erp_core.permissions import PermissionBundle
from erp_core.sdk import EngineHandle, ReadSpec, ensure_any_grant, permission_bundle
from erp_core.sdk.language import choice_labels
from erp_core.sdk.query import (
    OTHER_KEY,
    aggregate_sql,
    check_identifier,
    compile_list_filter,
    filter_fields,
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
)

from erp_reporting.exports import EXPORT_MAX_ROWS
from erp_reporting.groups import bucket_label, in_order, label, report_text
from erp_reporting.query_reports import cell_value

__all__ = [
    "BUILDER_MAX_GROUPS",
    "BUILDER_MAX_MEASURES",
    "BUILDER_MAX_ROWS",
    "BUILDER_TIMEOUT_MS",
    "FILE",
    "SCREEN",
    "Bounds",
    "run_builder",
    "validate_builder_definition",
]

#: Hard bounds for every builder run (server-side, §18 performance).
BUILDER_MAX_ROWS = 1000
BUILDER_MAX_GROUPS = 50
BUILDER_MAX_MEASURES = 5
BUILDER_TIMEOUT_MS = 10_000


@dataclass(frozen=True, slots=True)
class Bounds:
    """How much of a report is read at most."""

    #: Rows of a table whose definition sets no limit, and the most it may set.
    usual_rows: int
    rows: int
    #: Groups with a line of their own; the rest is added up in one more.
    groups: int


SCREEN: Final = Bounds(usual_rows=200, rows=BUILDER_MAX_ROWS, groups=BUILDER_MAX_GROUPS)
FILE: Final = Bounds(usual_rows=EXPORT_MAX_ROWS, rows=EXPORT_MAX_ROWS, groups=EXPORT_MAX_ROWS)

_MEASURES: frozenset[str] = frozenset({"count", "sum", "avg", "min", "max"})


#: What every statement here calls the entity's table. Statements spell it out
#: for the CI tenant-SQL guard; conditions take it from the read spec.
_BASE = "_base"


def _definition_error(message: str, field: str = "definition") -> errors.ValidationError:
    return errors.ValidationError(message, field_errors=[{"field": field, "message": message}])


def validate_builder_definition(definition: Any, bounds: Bounds = SCREEN) -> dict[str, Any]:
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
        measure, field = item.get("measure"), item.get("field")
        if not isinstance(measure, str) or measure not in _MEASURES:
            raise _definition_error(
                f"Invalid measure {measure!r}: use count, sum, avg, min or max",
                field="measures",
            )
        if field is not None and not isinstance(field, str):
            raise _definition_error(
                f"Invalid field {field!r} of measure {measure!r}: must be a field name",
                field="measures",
            )
    if measures and group_by is None:
        raise _definition_error("Report definition 'measures' need a 'group_by'")
    sort = definition.get("sort")
    if sort is not None and (not isinstance(sort, str) or not sort):
        raise _definition_error("Report definition 'sort' must be a field name")
    limit = definition.get("limit", bounds.usual_rows)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise _definition_error("Report definition 'limit' must be a positive integer")
    return {
        "fields": list(fields),
        "filters": dict(filters) if filters is not None else None,
        "group_by": group_by,
        "bucket": bucket,
        "measures": [dict(item) for item in measures],
        "sort": sort,
        "limit": min(limit, bounds.rows),
    }


async def run_builder(
    engine: EngineHandle,
    entity_key: str,
    definition: dict[str, Any],
    *,
    language: str = "en",
    bounds: Bounds = SCREEN,
) -> dict[str, Any]:
    """Run a validated builder definition as the caller (record rules apply)."""
    cleaned = validate_builder_definition(definition, bounds)
    await engine.tx.connection.execute(f"SET LOCAL statement_timeout = '{BUILDER_TIMEOUT_MS}ms'")
    if cleaned["group_by"] is not None:
        return await _run_grouped(
            engine, entity_key, cleaned, language=language, most=bounds.groups
        )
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


async def _ensure_may_report(
    engine: EngineHandle, grants: PermissionBundle, entity_key: str
) -> None:
    """403 unless the caller may read the records and build reports on them.

    People read reports with their right to read; a scope of a service account
    names ``report`` on its own (ADR 0014).
    """
    await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    if engine.account is not None:
        await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="report")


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
    await _ensure_may_report(engine, grants, entity_key)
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
    filtered = len(params)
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
    total_rows = len(page)
    if overflow:
        total_rows = await engine.tx.connection.fetchval(
            f'SELECT COUNT(*) FROM {qualified(bundle)} AS "_base"'
            f""" WHERE "_base".tenant_id = $1 AND {" AND ".join(clauses)}""",
            *params[:filtered],
        )
    numeric = await _numeric_columns(engine, bundle, cleaned["fields"])
    items = []
    for row in page:
        document = strip_unreadable(row_to_document(dict(row), spec), readable=readable)
        document.update({name: row[alias] for alias, name in linked.items()})
        items.append(
            {
                name: _amount(value) if name in numeric else cell_value(value)
                for name, value in document.items()
            }
        )
    columns = [{"name": name, "label": name} for name in cleaned["fields"]]
    return {
        "entity": entity_key,
        "columns": columns,
        "rows": items,
        "truncated": overflow,
        "total": len(items),
        "total_rows": total_rows,
    }


async def _numeric_columns(engine: EngineHandle, bundle: ReadSpec, names: list[str]) -> set[str]:
    """The columns that hold numbers; a custom one arrives as text or as a float."""
    found: set[str] = set()
    targets = {field.name: field.target for field in bundle.entity.fields}
    for name in names:
        link, dot, leaf = name.partition(".")
        spec = bundle.spec
        if dot:
            target = targets.get(link)
            if target is None:  # pragma: no cover - the column was resolved before
                continue
            spec = (await read_spec(engine.tx, engine.tenant_id, target))[0].spec
        declared = filter_fields(spec).get(leaf or link)
        if declared is not None and declared.fieldtype in ("int", "decimal"):
            found.add(name)
    return found


def _amount(value: Any) -> Any:
    """A number as it was entered, decimals included."""
    if not isinstance(value, str | float):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return value


async def _run_grouped(
    engine: EngineHandle, entity_key: str, cleaned: dict[str, Any], *, language: str, most: int
) -> dict[str, Any]:
    """Group visible rows and reduce each group (aggregate path).

    ``most`` groups get a line of their own: the newest periods, else the
    largest groups by the first measure, as on the cards of the start page.
    All others are added up in the line "Other".
    """
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key, alias=_BASE)
    spec = bundle.spec
    grants = await permission_bundle(engine, entity_key)
    await _ensure_may_report(engine, grants, entity_key)
    readable = readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )
    group_by = str(cleaned["group_by"])
    group_expr, group_type, is_date = resolve_group_field(
        entity_key=entity_key,
        spec=spec,
        readable=readable,
        group_by=group_by,
        bucket=cleaned["bucket"],
    )
    asked = cleaned["measures"] or [{"measure": "count"}]
    selects: list[str] = []
    for item in asked:
        measure = str(item.get("measure", "count"))
        value = resolve_measure_field(
            entity_key=entity_key,
            spec=spec,
            readable=readable,
            measure=measure,
            field=item.get("field"),
        )
        # Its HAVING is not for here: it would drop a whole group because one
        # of the measures has nothing to work on.
        reduced = aggregate_sql(measure, value[0] if value else None)[0]
        selects.append(_average_sql(reduced) if measure == "avg" else reduced)
    select_list = ", ".join(f"{part} AS v{i}" for i, part in enumerate(selects))
    clauses, params = await _base_where(
        engine, bundle=bundle, grants=grants, entity_key=entity_key, filters=cleaned["filters"]
    )
    where = " AND ".join(clauses)
    # The records without a date come first, or a limit would cut them off
    # unseen. They take none of the places.
    order = "1 DESC NULLS FIRST" if is_date else "2 DESC NULLS LAST, 1 ASC NULLS LAST"
    # NOTE: no user input reaches SQL here: the group expression comes
    # from the aggregate resolver (quoted identifiers from metadata) and
    # every value travels as a bound parameter.
    rows = await engine.tx.connection.fetch(
        f'SELECT {group_expr} AS gkey, {select_list} FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}'
        f" GROUP BY 1 ORDER BY {order}"
        f" LIMIT ${len(params) + 1}",
        *params,
        most + 2,
    )
    places = most + 1 if is_date and rows and rows[0]["gkey"] is None else most
    kept = rows[:places]
    overflow = len(rows) > places
    if is_date:
        groups = _periods(kept, bucket=group_type, language=language)
    else:
        keys = [str(row["gkey"]) for row in kept if row["gkey"] is not None]
        target = next(
            (field.target for field in bundle.entity.fields if field.name == group_by), None
        )
        names: dict[str, str] = {}
        if group_type == "link" and target is not None:
            names = await link_labels(engine, target_key=target, keys=keys)
        elif group_type == "select":
            names = (await choice_labels(engine, entity_key, language=language)).get(group_by, {})
        groups = [
            _group(key, label(group_type, key, names, language), row)
            for row in kept
            for key in [None if row["gkey"] is None else str(row["gkey"])]
        ]
        groups.sort(key=lambda group: in_order(group["key"], group["label"]))
    if overflow:
        condition, value = _not_among(
            group_expr, [row["gkey"] for row in kept], is_date=is_date, mark=f"${len(params) + 1}"
        )
        rest = await engine.tx.connection.fetchrow(
            f'SELECT COUNT(*) AS records, {select_list} FROM {qualified(bundle)} AS "_base"'
            f' WHERE "_base".tenant_id = $1 AND {where}'
            f" AND {condition}",
            *params,
            value,
        )
        other = _group(OTHER_KEY, report_text("reporting.groups.other", language), rest)
        groups.append({**other, "other": True, "records": int(rest["records"])})
    total_rows = await engine.tx.connection.fetchval(
        f'SELECT COUNT(*) FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}',
        *params,
    )
    measures = [
        {"measure": str(item.get("measure", "count")), "field": item.get("field")} for item in asked
    ]
    return {
        "entity": entity_key,
        "group_by": group_by,
        "bucket": group_type if is_date else None,
        "measures": measures,
        "groups": groups,
        **_as_table(group_by, measures, groups),
        "truncated": overflow,
        "total_rows": int(total_rows or 0),
    }


def _group(key: str | None, name: str, row: Any) -> dict[str, Any]:
    """One line; its measures are the columns of ``row`` after the first."""
    values = [_measured(value) for value in list(row)[1:]]
    return {"key": key, "label": name, "value": values[0], "values": values}


def _periods(rows: list[Any], *, bucket: str, language: str) -> list[dict[str, Any]]:
    """The lines of a report by date, the oldest first and the undated last."""
    dated: list[tuple[datetime, Any]] = [
        (row["gkey"], row) for row in rows if row["gkey"] is not None
    ]
    dated.sort(key=lambda item: item[0])
    return [
        *(
            _group(start.date().isoformat(), bucket_label(start, bucket, language), row)
            for start, row in dated
        ),
        *(
            _group(None, report_text("reporting.groups.not_set", language), row)
            for row in rows
            if row["gkey"] is None
        ),
    ]


def _not_among(group_expr: str, keys: list[Any], *, is_date: bool, mark: str) -> tuple[str, Any]:
    """The condition for the records of no group in ``keys``, and its value for ``mark``."""
    known = [key for key in keys if key is not None]
    if is_date:  # The newest have a line, so the others are older.
        return f"{group_expr} < {mark}", min(known)
    unset = "" if None in keys else f" OR {group_expr} IS NULL"
    return f"(NOT ({group_expr} = ANY({mark})){unset})", known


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
            dict(zip(names, [group["label"], *group["values"]], strict=True)) for group in groups
        ],
    }


def _measured(value: Any) -> int | Decimal | None:
    """An exact number without the zeros the database adds: ``3.5``, not ``3.5000000000000000``."""
    if not isinstance(value, Decimal):
        return None if value is None else int(value)
    text = format(value, "f")
    return Decimal(text.rstrip("0").rstrip(".") if "." in text else text)


def _average_sql(average: str) -> str:
    """The average to 15 digits, what a spreadsheet keeps, but never less than cents."""
    whole = f"length(trunc(abs({average}))::text)"
    return f"ROUND({average}, GREATEST(2, 15 - {whole}))"
