"""Which parts of a list are read one by one, each with an index of its own (issue #573).

An index of ``(tenant_id, column, modified_at DESC, id)`` has the documents with one
value of ``column`` in the default order of lists (ADR 0006, decision 7). Three
kinds of lists want more than one value: a filter for several, a filter for all
but some, and "their own documents or those shared with them". For these
:func:`list_parts` says how the list divides; :mod:`erp_core.data.pages` reads a
page of each part and merges them.

Who sees what is not decided here. The answer has the record clause, which holds for
every part. For "their own or shared" the two filters that make up that
clause (:func:`~erp_api.resource.compiled._reached_documents`) go to two parts
instead: together, Postgres can't tell how few documents they leave, and reads the
part of the owner as a whole (ADR 0006, decision 8).
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

from erp_core.data.pages import EVERYTHING, PagePart, Reached, values_sql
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

#: How long the engine remembers which indexes of a table are ready. An old answer
#: costs a list its speed for this long and never changes its documents.
INDEX_ANSWER_SECONDS: Final = 60.0
_index_answers: dict[tuple[str, str], tuple[float, frozenset[str]]] = {}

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
) -> Reached:
    """Which rows of the list the caller reaches, and how it divides, if that helps.

    ``filtered`` says whether the parts replace ``filter_node``, and only that. The
    values are added to ``params``, whose first is the tenant.
    """
    parts: tuple[PagePart, ...] = ()
    filters = [*_conditions(filter_node)]
    if not bundle.spec.is_child and limit <= _LIST_LIMIT_MAX and _newest_first(sort):
        reached = await _reached_documents(engine, grants, bundle.entity.key, "read")
        rule = reached[0] if reached else None
        conditions = [*filters, *_conditions(rule)]
        if len(reached) > 1:
            parts = await _own_and_shared(engine, bundle, conditions, reached, params)
            if parts:
                return Reached(None, parts)
        else:
            parts = await _by_value(engine, bundle, conditions, params)
    clause, values = await _record_clause(
        engine, grants, bundle.spec, bundle.entity.key, "read", offset=len(params)
    )
    params.extend(values)
    # Divided by its one condition: that is the filter's, or the rule's in the clause.
    return Reached(
        EVERYTHING if clause is None else clause, parts, filtered=bool(parts and filters)
    )


async def _own_and_shared(
    engine: EngineHandle,
    bundle: CompiledRequest,
    conditions: Sequence[_Condition],
    reached: Sequence[_Condition | None],
    params: list[Any],
) -> tuple[PagePart, ...]:
    """What the role shows and what only a share does; nothing if no index has the first."""
    rule, shares = reached
    columns = await _columns_in_list_order(engine, bundle)
    if (
        rule is None
        or shares is None
        or not any(_choice(bundle, columns, one) for one in _conditions(rule))
    ):
        return ()
    passes_rule = _bind(bundle, rule, params)
    is_shared = _bind(bundle, shares, params)
    return (
        *(
            replace(part, where=f"{passes_rule} AND {part.where}")
            for part in await _by_value(engine, bundle, conditions, params) or [PagePart("TRUE")]
        ),
        # Few, so the filter alone finds them.
        PagePart(f"{is_shared} AND {passes_rule} IS NOT TRUE"),
    )


async def _by_value(
    engine: EngineHandle,
    bundle: CompiledRequest,
    conditions: Sequence[_Condition],
    params: list[Any],
) -> tuple[PagePart, ...]:
    """A part for each value that the only condition of the list leaves.

    With a second condition a value may have no document that fits it. Its part
    would then read all documents with the value to find that out, where the list
    as one is full after a few of another value (ADR 0006, decision 8).
    """
    if len(conditions) != 1 or conditions[0].get("op") not in ("in", "!=", "not_in"):
        return ()
    choice = _choice(bundle, await _columns_in_list_order(engine, bundle), conditions[0])
    if choice is None or choice.parts > MAX_PARTS:
        return ()
    column = bundle.column(choice.field.column)
    if choice.all_but:
        params.append(list(choice.values))
        each = values_sql(
            column=column,
            source=_qualified(bundle),
            where="tenant_id = $1",
            wanted=f'"value" <> ALL(${len(params)})',
        )
        return (PagePart(f'{column} = "each"."value"', each=each),)
    if choice.parts == 1:
        return ()  # one index already has the order of the whole
    first = len(params) + 1
    params.extend(choice.values)
    return tuple(PagePart(f"{column} = ${first + number}") for number in range(choice.parts))


async def _columns_in_list_order(engine: EngineHandle, bundle: CompiledRequest) -> frozenset[str]:
    """The columns of the table with an index for :func:`list_parts`, as of a short time ago."""
    if bundle.spec.source is not None:
        return frozenset()  # the shared table of entities made in the app has none (ADR 0016)
    table = (bundle.schema, bundle.table)
    until, columns = _index_answers.get(table, (0.0, frozenset[str]()))
    if until <= time.monotonic():
        columns = await columns_in_list_order(engine.tx.connection, *table)
        _index_answers[table] = (time.monotonic() + INDEX_ANSWER_SECONDS, columns)
    return columns


def _newest_first(sort: _SortPlan) -> bool:
    return sort.column == "modified_at" and sort.direction == "desc" and not sort.nullable


def _conditions(node: _Condition | None) -> Iterator[_Condition]:
    """The conditions that must all hold for ``node`` to hold; an "or" is one of them."""
    if node is None:
        return
    if "and" in node:
        for child in node["and"]:
            yield from _conditions(child)
    else:
        yield node


def _choice(
    bundle: CompiledRequest, columns: frozenset[str], condition: _Condition
) -> _Choice | None:
    """The values that ``condition`` picks of a column in ``columns``, if it does that."""
    op = condition.get("op")
    field = _filter_fields(bundle.spec, table_alias=bundle.alias).get(condition.get("field", ""))
    if field is None or field.column not in columns or op not in ("=", "in", "!=", "not_in"):
        return None
    listed = condition["value"] if op in ("in", "not_in") else [condition["value"]]
    # Two spellings of one value would show its documents twice.
    values = tuple(
        dict.fromkeys(coerce_value(one, field.fieldtype, name=field.name) for one in listed)
    )
    if op in ("=", "in"):
        return _Choice(field, values, all_but=False, parts=len(values))
    options = next(
        (
            select_choices(item.options)
            for item in bundle.entity.fields
            if item.type == "select" and item.name == field.name
        ),
        None,
    )
    if options is None:
        return None  # it can have any number of values, and each would be a part
    return _Choice(field, values, all_but=True, parts=max(len(options) - len(values), 1))


def _bind(bundle: CompiledRequest, node: _Condition, params: list[Any]) -> str:
    sql, values = _compile_rule_node(
        node, bundle.spec, tenant_id=params[0], offset=len(params), table_alias=bundle.alias
    )
    params.extend(values)
    return sql or "TRUE"
