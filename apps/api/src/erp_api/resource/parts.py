"""Which parts of a list are read one by one, each with an index of its own (issue #573).

An index of ``(tenant_id, column, modified_at DESC, id)`` has the documents with one
value of ``column`` in the default order of lists (ADR 0006, decision 7). Three
kinds of lists want more than one value: a filter for several, a filter for all
but some, and "their own documents or those shared with them". For these
:func:`list_parts` says how the list divides; :mod:`erp_core.data.pages` reads a
page of each part and merges them.

Who sees what is not decided here. A list of all the caller reaches has the record
clause in every part. For "their own or shared" the two filters that make up that
clause (:func:`~erp_api.resource.compiled._reached_documents`) go to two parts
instead: together, Postgres can't tell how few documents they leave, and reads the
part of the owner as a whole (ADR 0006, decision 8).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any, Final

from erp_core.data.pages import PagePart, values_sql
from erp_core.engine import EngineHandle
from erp_core.filters import FilterField, coerce_value
from erp_core.i18n.metadata_labels import select_choices
from erp_core.metadata.indexes import columns_in_list_order
from erp_core.permissions import PermissionBundle

from erp_api.resource.common import _LIST_LIMIT_MAX, _filter_fields
from erp_api.resource.compiled import (
    CompiledRequest,
    _compile_rule_node,
    _qualified,
    _reached_documents,
    _record_clause,
)
from erp_api.resource.filters import _SortPlan

#: More parts than this are read as one list: each takes some pages of its index,
#: while many values together are rarely hard to find (ADR 0006, decision 8).
MAX_PARTS: Final = 20

_Condition = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _Choice:
    """A condition that picks values of a column with an index: each value is a part."""

    field: FilterField
    values: tuple[Any, ...]
    #: Whether it picks the values, or all but these.
    all_but: bool
    #: How many parts it makes, at most.
    parts: int


async def list_parts(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    sort: _SortPlan,
    filter_node: _Condition | None,
    limit: int,
    params: list[Any],
) -> list[PagePart]:
    """How the list divides, or nothing when it is better read as one.

    The parts hold what the record clause of the list says, each its share of it,
    so the clause must not be added to them. They don't replace ``filter_node``.
    The values are added to ``params``, whose first is the tenant.
    """
    if bundle.spec.is_child or limit > _LIST_LIMIT_MAX or not _newest_first(sort):
        return []
    reached = await _reached_documents(engine, grants, bundle.entity.key, "read")
    rule = reached[0] if reached else None
    shares = reached[1] if len(reached) > 1 else None
    if shares is None and not any(
        leaf.get("op") in ("in", "!=", "not_in")
        for node in (filter_node, rule)
        for leaf in _conditions(node)
    ):
        return []
    columns = await columns_in_list_order(engine.tx.connection, bundle.schema, bundle.table)
    if not columns:
        return []
    of_filter = _choices(bundle, columns, filter_node)
    of_rule = _choices(bundle, columns, rule)
    if rule is None or shares is None or not of_rule:
        chosen = _within_limit(of_filter if shares is not None else [*of_filter, *of_rule])
        if not chosen:
            return []
        clause, values = await _record_clause(
            engine, grants, bundle.spec, bundle.entity.key, "read", offset=len(params)
        )
        params.extend(values)
        return _combined(bundle, chosen, params, clause)
    passes_rule = _bind(bundle, rule, params)
    is_shared = _bind(bundle, shares, params)
    return [
        *_combined(bundle, _within_limit([*of_filter, *of_rule]), params, passes_rule),
        # Few, so the filter alone finds them.
        PagePart(f"{is_shared} AND {passes_rule} IS NOT TRUE"),
    ]


def _newest_first(sort: _SortPlan) -> bool:
    return sort.column == "modified_at" and sort.direction == "desc" and not sort.nullable


def _conditions(node: _Condition | None) -> Iterator[_Condition]:
    """The conditions that must all hold for ``node`` to hold."""
    if node is None:
        return
    if "and" in node:
        for child in node["and"]:
            yield from _conditions(child)
    elif "field" in node:
        yield node


def _choices(
    bundle: CompiledRequest, columns: frozenset[str], node: _Condition | None
) -> list[_Choice]:
    """The conditions of ``node`` on a column in ``columns``, those for one value too."""
    fields = _filter_fields(bundle.spec, table_alias=bundle.alias)
    options = {
        item.name: len(select_choices(item.options))
        for item in bundle.entity.fields
        if item.type == "select"
    }
    found: list[_Choice] = []
    for leaf in _conditions(node):
        field, op = fields.get(leaf["field"]), leaf.get("op")
        if field is None or field.column not in columns:
            continue
        if op not in ("=", "in", "!=", "not_in"):
            continue
        listed = leaf["value"] if op in ("in", "not_in") else [leaf["value"]]
        # Two spellings of one value would show its documents twice.
        values = tuple(
            dict.fromkeys(coerce_value(one, field.fieldtype, name=field.name) for one in listed)
        )
        if op in ("=", "in"):
            found.append(_Choice(field, values, all_but=False, parts=len(values)))
        elif field.name in options:
            # Other columns can have any number of values, and each would be a part.
            left = max(options[field.name] - len(values), 1)
            found.append(_Choice(field, values, all_but=True, parts=left))
    return found


def _within_limit(choices: Sequence[_Choice]) -> list[_Choice]:
    """As many of the choices as give no more than :data:`MAX_PARTS` parts together."""
    parts = 1
    taken: list[_Choice] = []
    for choice in sorted(choices, key=lambda choice: choice.parts):
        if choice.parts == 1 and not choice.all_but:
            continue  # one index already has the order of the whole
        if parts * choice.parts > MAX_PARTS or (
            choice.all_but and any(other.all_but for other in taken)
        ):
            continue
        parts *= choice.parts
        taken.append(choice)
    return taken


def _combined(
    bundle: CompiledRequest, choices: Sequence[_Choice], params: list[Any], clause: str | None
) -> list[PagePart]:
    """A part for each combination of the values of ``choices``, all of them with ``clause``."""
    each: str | None = None
    values: list[list[str]] = []
    for choice in choices:
        column = bundle.column(choice.field.column)
        if choice.all_but:
            params.append(list(choice.values))
            each = values_sql(
                column=column,
                source=_qualified(bundle),
                where="tenant_id = $1",
                wanted=f'"value" <> ALL(${len(params)})',
            )
            values.append([f'{column} = "each"."value"'])
        else:
            first = len(params) + 1
            params.extend(choice.values)
            values.append([f"{column} = ${first + number}" for number in range(choice.parts)])
    always = [] if clause is None else [clause]
    return [
        PagePart(" AND ".join([*always, *conditions]) or "TRUE", each=each)
        for conditions in product(*values)
    ]


def _bind(bundle: CompiledRequest, node: _Condition, params: list[Any]) -> str:
    sql, values = _compile_rule_node(
        node, bundle.spec, tenant_id=params[0], offset=len(params), table_alias=bundle.alias
    )
    params.extend(values)
    return sql or "TRUE"
