"""Which parts of a list are read one by one, each with an index of its own (issue #573).

An index of ``(tenant_id, column, modified_at DESC, id)`` has the documents with one
value of ``column`` in the default order of lists (ADR 0006, decision 7). Three
kinds of lists want more than one value: a filter for several, a filter for all
but some, and "their own documents or those shared with them". For these
:func:`list_parts` says how the list divides; :mod:`erp_core.data.pages` reads a
page of each part and merges them.

A part only narrows. The list's filter and the caller's access rule stay in the
statement of every part, so a mistake here could leave a document out or show it
twice, but never one that the caller may not see.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import product
from typing import TYPE_CHECKING, Any, Final, cast

from erp_core.data.pages import PagePart, values_sql
from erp_core.engine import EngineHandle
from erp_core.filters import FilterField, compile_filter, compile_to_sql
from erp_core.i18n.metadata_labels import select_choices
from erp_core.metadata.indexes import columns_in_list_order
from erp_core.permissions import PermissionBundle

from erp_api.resource.common import _LIST_LIMIT_MAX, _filter_fields, _offset_placeholders
from erp_api.resource.compiled import CompiledRequest, _qualified, _reached_documents
from erp_api.resource.filters import _SortPlan

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

#: More parts than this are read as one list: each takes some pages of its index,
#: while many values together are rarely hard to find (ADR 0006, decision 8).
MAX_PARTS: Final = 20

_Condition = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _Choice:
    """A condition that picks some of a column's values: each of them is a part."""

    condition: _Condition
    field: FilterField
    #: How many parts it makes, at most.
    parts: int

    @property
    def is_all_but(self) -> bool:
        return self.condition["op"] in ("!=", "not_in")

    @property
    def divides(self) -> bool:
        """Whether an index can't have the order of the whole by itself."""
        return self.parts > 1 or self.is_all_but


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

    Adds the values its conditions bind to ``params``. The tenant is ``$1``.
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
    of_rule = _choices(bundle, columns, rule)
    of_filter = [choice for choice in _choices(bundle, columns, filter_node) if choice.divides]
    build = _Parts(bundle, params)
    if shares is not None:
        # Whoever passes the rule passes these, so the rest is only what is shared.
        own = _within_limit(of_rule)
        if own:
            parts = build.combined([*own, *_within_limit(of_filter, already=own)])
            passes_none = build.none_of([choice.condition for choice in own])
            return [*parts, PagePart(f"{build.sql(shares)} AND {passes_none}")]
        of_rule = []
    return build.combined(
        _within_limit([choice for choice in (*of_filter, *of_rule) if choice.divides])
    )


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
    """The conditions of ``node`` that divide a list by a column with an index for it."""
    fields = _filter_fields(bundle.spec, table_alias=bundle.alias)
    options = {
        item.name: len(select_choices(item.options))
        for item in bundle.entity.fields
        if item.type == "select"
    }
    found: list[_Choice] = []
    for leaf in _conditions(node):
        field = fields.get(leaf["field"])
        if field is None or field.custom_key is not None or field.column not in columns:
            continue
        op, value = leaf.get("op"), leaf.get("value")
        if op == "=":
            found.append(_Choice(leaf, field, 1))
        elif op == "in":
            found.append(_Choice(leaf, field, len(value or ())))
        elif op in ("!=", "not_in") and field.name in options:
            # Other columns can have any number of values, and each would be a part.
            unwanted = 1 if op == "!=" else len(value or ())
            found.append(_Choice(leaf, field, max(options[field.name] - unwanted, 1)))
    return found


def _within_limit(choices: Sequence[_Choice], *, already: Sequence[_Choice] = ()) -> list[_Choice]:
    """As many of the choices as give no more than :data:`MAX_PARTS` parts together."""
    parts = 1
    for choice in already:
        parts *= choice.parts
    has_all_but = any(choice.is_all_but for choice in already)
    taken: list[_Choice] = []
    for choice in sorted(choices, key=lambda choice: choice.parts):
        if parts * choice.parts > MAX_PARTS or (has_all_but and choice.is_all_but):
            continue
        parts *= choice.parts
        has_all_but = has_all_but or choice.is_all_but
        taken.append(choice)
    return taken


class _Parts:
    """Writes the conditions of the parts and binds their values."""

    def __init__(self, bundle: CompiledRequest, params: list[Any]) -> None:
        self._bundle = bundle
        self._params = params

    def combined(self, choices: Sequence[_Choice]) -> list[PagePart]:
        """A part for each combination of the values of ``choices``."""
        if not choices:
            return []
        each = next((self._other_values(item) for item in choices if item.is_all_but), None)
        return [
            PagePart(" AND ".join(conditions), each=each)
            for conditions in product(*(self._values(choice) for choice in choices))
        ]

    def none_of(self, conditions: Sequence[_Condition]) -> str:
        """The documents that don't meet all of ``conditions``, those without a value too."""
        return f"({self.sql({'and': list(conditions)})} IS NOT TRUE)"

    def sql(self, node: _Condition, fields: Mapping[str, FilterField] | None = None) -> str:
        predicate = compile_filter(
            node,
            fields=fields or _filter_fields(self._bundle.spec, table_alias=self._bundle.alias),
            tenant_id=self._params[0],
        )
        text, bound = compile_to_sql(cast("ColumnElement[bool]", predicate))  # there is a node
        placed = _offset_placeholders(text, len(self._params))
        self._params.extend(bound.values())
        return f"({placed})"

    def _values(self, choice: _Choice) -> list[str]:
        name = choice.field.name
        if choice.is_all_but:
            return [f'{self._bundle.column(choice.field.column)} = "each"."value"']
        value = choice.condition["value"]
        conditions: dict[Any, str] = {}
        for one in [value] if choice.condition["op"] == "=" else value:
            sql = self.sql({"field": name, "op": "=", "value": one})
            # Two spellings of one value would show its documents twice.
            if self._params[-1] in conditions:
                self._params.pop()
            else:
                conditions[self._params[-1]] = sql
        return list(conditions.values())

    def _other_values(self, choice: _Choice) -> str:
        found = replace(choice.field, column="value", table_alias=None)
        return values_sql(
            column=self._bundle.column(choice.field.column),
            source=_qualified(self._bundle),
            where="tenant_id = $1",
            wanted=self.sql(choice.condition, {found.name: found}),
        )
