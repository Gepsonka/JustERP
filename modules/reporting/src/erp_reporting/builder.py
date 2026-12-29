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

Amounts are never added up across currencies (:mod:`erp_reporting.currencies`):
as soon as a measure is an amount whose rows name their currency, a group has a
line per currency. The limits and "Other" go on counting groups.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from erp_core import errors
from erp_core.permissions import PermissionBundle
from erp_core.sdk import EngineHandle, ReadSpec, ensure_any_grant, permission_bundle
from erp_core.sdk.language import choice_labels
from erp_core.sdk.query import (
    EVERYTHING,
    OTHER_KEY,
    AmountCurrency,
    PagePart,
    Reached,
    aggregate_sql,
    amount_currency,
    check_identifier,
    compile_list_filter,
    filter_fields,
    link_labels,
    offset_placeholders,
    page_sql,
    places_sql,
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
from erp_core.time_zones import iso_text

from erp_reporting.currencies import (
    MAX_CURRENCIES,
    bound,
    heading,
    in_use,
    measure_name,
    of_measures,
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
    #: A grouped report has at most as many lines, one per group and currency.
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
    if fields == []:
        message = "This report has no fields. Open it and choose at least one."
        raise errors.ValidationError(
            message,
            field_errors=[{"field": "definition", "message": message}],
            code="reporting.error.no_fields",
        )
    if not isinstance(fields, list) or len(fields) > 100:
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
        return await _run_grouped(engine, entity_key, cleaned, language=language, bounds=bounds)
    return await _run_table(engine, entity_key, cleaned)


async def _base_where(
    engine: EngineHandle, *, bundle: Any, grants: Any, entity_key: str, filters: Any
) -> tuple[list[str], str, list[Any]]:
    """Soft-delete guard and filters DSL, then who may see what, with the tenant as ``$1``.

    The second condition is one of its own, so that no caller takes it for a filter.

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
    if clause is None:
        return clauses, EVERYTHING, params
    params.extend(record_params)
    return clauses, clause, params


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
    clauses, may_see, params = await _base_where(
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

    order_clause, currency, parts = await _order(engine, bundle, grants, cleaned["sort"], params)
    sorted_by = str(cleaned["sort"]).strip().removeprefix("-")
    if parts and sorted_by not in select_names:  # they are put in order together, by its value
        select_list += f', "{check_identifier("column", sorted_by)}"'
    names = list(cleaned["fields"])
    if currency is not None and currency.field not in names:
        select_list += f', {bound(currency, params)[0]} AS "_ccy"'
        params.extend(currency.params)
        linked["_ccy"] = _unused(heading(currency), names)
        place = names.index(sorted_by) + 1 if sorted_by in names else len(names)
        names.insert(place, linked["_ccy"])
    params.append(cleaned["limit"] + 1)
    rows = await engine.tx.connection.fetch(
        page_sql(
            columns=select_list,
            source=f'{qualified(bundle)} AS "_base"',
            name="_base",
            where=['"_base".tenant_id = $1', *clauses],
            reached=Reached(may_see),
            parts=parts,
            order_sql=order_clause,
            limit=f"${len(params)}",
        ),
        *params,
    )
    overflow = len(rows) > cleaned["limit"]
    page = rows[: cleaned["limit"]]
    total_rows = len(page)
    if overflow:
        total_rows = await engine.tx.connection.fetchval(
            f'SELECT COUNT(*) FROM {qualified(bundle)} AS "_base"'
            f""" WHERE "_base".tenant_id = $1 AND {" AND ".join(clauses)} AND ({may_see})""",
            *params[:filtered],
        )
    types = await _column_types(engine, bundle, cleaned["fields"])
    shown = {"id", *names}
    items = [
        _shown_row(
            {
                **strip_unreadable(row_to_document(dict(row), spec), readable=readable),
                **{name: row[alias] for alias, name in linked.items()},
            },
            shown,
            types,
        )
        for row in page
    ]
    columns = [{"name": name, "label": name} for name in names]
    return {
        "entity": entity_key,
        "columns": columns,
        "rows": items,
        "truncated": overflow,
        "total": len(items),
        "total_rows": total_rows,
    }


def _shown_row(
    document: dict[str, Any], shown: set[str], types: Mapping[str, str]
) -> dict[str, Any]:
    """The cells of a report line.

    Values in ``custom`` come along with every row; those nobody asked for stay here.
    """
    return {
        name: _cell(value, types.get(name)) for name, value in document.items() if name in shown
    }


async def _order(
    engine: EngineHandle,
    bundle: ReadSpec,
    grants: PermissionBundle,
    order_by: str | None,
    params: list[Any],
) -> tuple[str, AmountCurrency | None, Sequence[PagePart]]:
    """The order of a table, whose values it adds to ``params``, and the parts to read it in.

    5 EUR is neither more nor less than 1000 HUF, so amounts are sorted within
    their currency. It is returned to be shown, or nobody would understand the
    order; not the one of a linked document, which may be one the report only
    sorts by and does not show.
    """
    sort = await resolve_sort(engine, bundle=bundle, grants=grants, order_by=order_by)
    order = offset_placeholders(sort.order_sql, len(params))
    params.extend(sort.expr_params)
    if order_by is None:
        return order, None, sort.parts()
    name = order_by.strip().removeprefix("-") if sort.is_dot else str(sort.column)
    currency = await amount_currency(engine, bundle=bundle, grants=grants, name=name)
    if currency is None or currency.kind != "field":
        return order, None, sort.parts()
    sql, params[:] = bound(currency, params)
    return f"{sql} ASC NULLS LAST, {order}", None if sort.is_dot else currency, ()


async def _column_types(engine: EngineHandle, bundle: ReadSpec, names: list[str]) -> dict[str, str]:
    """The field type of each column that has one."""
    found: dict[str, str] = {}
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
        if declared is not None:
            found[name] = declared.fieldtype
    return found


def _cell(value: Any, fieldtype: str | None) -> Any:
    """A value for the table; one of a custom field arrives as text or as a float."""
    if fieldtype in ("int", "decimal"):
        return _amount(value)
    if fieldtype == "datetime" and isinstance(value, str):
        return iso_text(value)
    return cell_value(value)


def _amount(value: Any) -> Any:
    """A number as it was entered, decimals included."""
    if not isinstance(value, str | float):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return value


async def _run_grouped(
    engine: EngineHandle,
    entity_key: str,
    cleaned: dict[str, Any],
    *,
    language: str,
    bounds: Bounds,
) -> dict[str, Any]:
    """Group visible rows and reduce each group (aggregate path).

    ``bounds.groups`` groups get a line of their own: the newest periods, else
    the largest groups by the first measure, as on the cards of the start page.
    All others are added up in the line "Other". With amounts in several
    currencies a group, and "Other", have a line for each (:func:`_split_lines`).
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
    currencies = await of_measures(engine, bundle=bundle, grants=grants, asked=asked)
    clauses, may_see, params = await _base_where(
        engine, bundle=bundle, grants=grants, entity_key=entity_key, filters=cleaned["filters"]
    )
    where = " AND ".join([*clauses, f"({may_see})"])
    question = _Question(
        bundle=bundle,
        where=where,
        params=params,
        group_expr=group_expr,
        is_date=is_date,
        select_list=select_list,
        measure=str(asked[0].get("measure", "count")),
        by_amount=currencies.kinds[0] == "field",
    )
    if currencies.split is None:
        lines = await _whole_lines(engine, question, bounds)
    else:
        lines = await _split_lines(engine, question, currencies.split, bounds)
    if is_date:
        groups = _periods(lines.kept, bucket=group_type, language=language)
    else:
        keys = [str(row["gkey"]) for row in lines.kept if row["gkey"] is not None]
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
            for row in lines.kept
            for key in [None if row["gkey"] is None else str(row["gkey"])]
        ]
        groups.sort(key=lambda group: in_order(group["key"], group["label"]))
    for rest in lines.others:
        other = _group(OTHER_KEY, report_text("reporting.groups.other", language), rest)
        groups.append({**other, "other": True, "records": int(rest["records"])})
    measures = [
        {
            "measure": str(item.get("measure", "count")),
            "field": item.get("field"),
            **({} if kind is None else {"currency": kind}),
        }
        for item, kind in zip(asked, currencies.kinds, strict=True)
    ]
    return {
        "entity": entity_key,
        "group_by": group_by,
        "bucket": group_type if is_date else None,
        "measures": measures,
        "groups": groups,
        **({} if lines.currencies is None else {"currencies": lines.currencies}),
        **_as_table([group_by, heading(currencies.split)], measures, groups, language=language),
        "truncated": bool(lines.others),
        "total_rows": lines.total_rows,
    }


@dataclass(frozen=True, slots=True)
class _Question:
    """What a grouped report asks the database for."""

    bundle: ReadSpec
    where: str
    params: list[Any]
    group_expr: str
    is_date: bool
    #: The measures as ``v0``, ``v1``, ...; ``measure`` is what the first one does.
    select_list: str
    measure: str
    #: Whether the first measure has a currency per row.
    by_amount: bool


@dataclass(frozen=True, slots=True)
class _Lines:
    """The answer: the lines of the groups that have some, and what is left added up."""

    kept: list[Any]
    others: list[Any]
    total_rows: int
    #: For a report split by currency, all it has.
    currencies: list[dict[str, Any]] | None = None


async def _whole_lines(engine: EngineHandle, asked: _Question, bounds: Bounds) -> _Lines:
    """One line per group."""
    bundle, where, params, most = asked.bundle, asked.where, asked.params, bounds.groups
    # The records without a date come first, or a limit would cut them off
    # unseen. They take none of the places.
    order = "1 DESC NULLS FIRST" if asked.is_date else "2 DESC NULLS LAST, 1 ASC NULLS LAST"
    # NOTE: no user input reaches SQL here: the group expression comes
    # from the aggregate resolver (quoted identifiers from metadata) and
    # every value travels as a bound parameter.
    rows = await engine.tx.connection.fetch(
        f"SELECT {asked.group_expr} AS gkey, {asked.select_list}"
        f' FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}'
        f" GROUP BY 1 ORDER BY {order}"
        f" LIMIT ${len(params) + 1}",
        *params,
        most + 2,
    )
    kept = rows[: _places(asked, rows, most)]
    others: list[Any] = []
    if len(rows) > len(kept):
        condition, value = _not_among(asked, kept, mark=f"${len(params) + 1}")
        others = await engine.tx.connection.fetch(
            f'SELECT COUNT(*) AS records, {asked.select_list} FROM {qualified(bundle)} AS "_base"'
            f' WHERE "_base".tenant_id = $1 AND {where}'
            f" AND {condition}",
            *params,
            value,
        )
    total_rows = await engine.tx.connection.fetchval(
        f'SELECT COUNT(*) FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}',
        *params,
    )
    return _Lines(kept=kept, others=others, total_rows=int(total_rows or 0))


async def _split_lines(
    engine: EngineHandle, asked: _Question, currency: AmountCurrency, bounds: Bounds
) -> _Lines:
    """One line per group and currency; a group is shown with all of its lines or not at all.

    Which groups are the largest is said by :func:`erp_core.sdk.query.places_sql`.
    """
    bundle, where = asked.bundle, asked.where
    ccy, params = bound(currency, asked.params)
    counted = await engine.tx.connection.fetch(
        f'SELECT {ccy} AS ccy, COUNT(*) AS records FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}'
        f" GROUP BY 1 LIMIT ${len(params) + 1}",
        *params,
        MAX_CURRENCIES + 1,
    )
    currencies = in_use(counted)
    placed = places_sql(
        f"SELECT {asked.group_expr} AS gkey, {ccy} AS ccy, {asked.select_list}"
        f' FROM {qualified(bundle)} AS "_base"'
        f' WHERE "_base".tenant_id = $1 AND {where}'
        " GROUP BY 1, 2",
        by_date=asked.is_date,
        measure=asked.measure,
        split=asked.by_amount,
    )
    rows = await engine.tx.connection.fetch(
        f"SELECT * FROM ({placed}) AS placed WHERE place <= ${len(params) + 1}"
        f" ORDER BY place LIMIT ${len(params) + 2}",
        *params,
        bounds.groups + 2,
        bounds.rows + 1,
    )
    last = _places(asked, rows, bounds.groups)
    if len(rows) > bounds.rows:  # The last group read may have more lines.
        last = min(last, rows[-1]["place"] - 1)
    order = {item["currency"]: index for index, item in enumerate(currencies)}
    kept = sorted(
        (row for row in rows if row["place"] <= last),
        key=lambda row: order.get(row["ccy"], len(order)),
    )
    others: list[Any] = []
    if len(rows) > len(kept):
        condition, value = _not_among(asked, kept, mark=f"${len(params) + 1}")
        others = await engine.tx.connection.fetch(
            f"SELECT {ccy} AS ccy, COUNT(*) AS records, {asked.select_list}"
            f' FROM {qualified(bundle)} AS "_base"'
            f' WHERE "_base".tenant_id = $1 AND {where}'
            f" AND {condition} GROUP BY 1",
            *params,
            value,
        )
        others.sort(key=lambda row: order.get(row["ccy"], len(order)))
    return _Lines(
        kept=kept,
        others=others,
        total_rows=sum(item["records"] for item in currencies),
        currencies=currencies,
    )


def _places(asked: _Question, rows: list[Any], most: int) -> int:
    """How many groups have lines; the one without a date takes no place."""
    return most + 1 if asked.is_date and rows and rows[0]["gkey"] is None else most


def _group(key: str | None, name: str, row: Any) -> dict[str, Any]:
    """One line; its measures are the columns ``v0``, ``v1``, ... of ``row``."""
    cells = dict(row)
    values = [_measured(value) for column, value in cells.items() if column.startswith("v")]
    line = {"key": key, "label": name, "value": values[0], "values": values}
    return {**line, "currency": cells["ccy"]} if "ccy" in cells else line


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


def _not_among(asked: _Question, kept: list[Any], *, mark: str) -> tuple[str, Any]:
    """The condition for the records of no group in ``kept``, and its value for ``mark``."""
    group_expr, keys = asked.group_expr, {row["gkey"] for row in kept}
    known = [key for key in keys if key is not None]
    if asked.is_date:  # The newest have a line, so the others are older.
        return f"{group_expr} < {mark}", min(known)
    unset = "" if None in keys else f" OR {group_expr} IS NULL"
    return f"(NOT ({group_expr} = ANY({mark})){unset})", known


def _as_table(
    first: list[str],
    measures: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    *,
    language: str,
) -> dict[str, Any]:
    """The groups as ``columns`` and ``rows``, the shape of every other report.

    Files are written from it. A measure is called as on the screen (``sum(total)``).
    ``first`` names the group and the currency; the latter is empty without one.
    """
    names: list[str] = []
    for name in (*filter(None, first), *(measure_name(item, language) for item in measures)):
        names.append(_unused(name, names))
    unset = report_text("reporting.groups.not_set", language)
    rows = [
        [
            group["label"],
            *([group["currency"] or unset] if "currency" in group else []),
            *group["values"],
        ]
        for group in groups
    ]
    return {
        "columns": [{"name": name, "label": name} for name in names],
        "rows": [dict(zip(names, row, strict=True)) for row in rows],
    }


def _unused(name: str, names: list[str]) -> str:
    """A field may be called ``count``, and a measure be asked for twice."""
    while name in names:
        name += "_"
    return name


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
