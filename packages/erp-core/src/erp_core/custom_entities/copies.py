"""Typed copies of values: which fields get one, and what is in it (ADR 0016).

The records of an entity made in the app are in ``custom``. A field that lists
filter or sort by also has its value in a typed column with an index, a *copy*.
Copies are never read as the value: a record is shown from ``custom``, and a
copy that is not complete is not used at all.

They are filled in one place, :func:`fill_copies`, the last hook before a write
to the two shared tables (:mod:`erp_core.kernel.document_guards` puts it there).
So every write fills them, in its own statement, whoever makes it, and nobody can
write a copy by hand.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, override
from uuid import UUID

from erp_core import errors
from erp_core.custom_values import custom_value_sql, json_value_sql
from erp_core.data.write_hooks import WriteEvent
from erp_core.data.writes import Expr, JsonbMerge, JsonbWithout, WriteError
from erp_core.data.writes.expressions import Binder
from erp_core.data.writes.rowstore import SqlStore, store_for
from erp_core.filters import FieldType
from erp_core.kernel.schema.records import COPY_COLUMNS, copy_kind

__all__ = [
    "MAX_TEXT",
    "Copy",
    "Layout",
    "Wanted",
    "choose_copies",
    "copy_sql",
    "fill_copies",
    "lock_layout",
    "wanted_copies",
]

#: The longest text that a field with a copy can hold: an index entry has a limit.
MAX_TEXT: Final = 500

#: How the values of a field type compare, for the types that can have a copy.
#: Long texts have none, and yes/no fields too few values to gain from one.
_VALUE_TYPES: Final[dict[str, FieldType]] = {
    "data": "text",
    "select": "text",
    "int": "int",
    "decimal": "decimal",
    "currency": "decimal",
    "percent": "decimal",
    "quantity": "decimal",
    "date": "date",
    "datetime": "datetime",
    "link": "uuid",
    "dynamic_link": "uuid",
}
_KINDS: Final[dict[FieldType, str]] = {
    "text": "text",
    "int": "number",
    "decimal": "number",
    "date": "date",
    "datetime": "moment",
    "uuid": "link",
}
_UNIQUE: Final = "unique"


@dataclass(frozen=True, slots=True)
class Copy:
    """The column that repeats the value of a field."""

    column: str
    field: str
    value_type: FieldType
    is_complete: bool

    @property
    def for_unique(self) -> bool:
        """Whether it only keeps values unique; lists use the other kinds."""
        return copy_kind(self.column) == _UNIQUE


@dataclass(frozen=True, slots=True)
class Wanted:
    """A field that would gain from a copy of this kind."""

    field: str
    kind: str
    value_type: FieldType


# ---------------------------------------------------------------------------
# Which fields
# ---------------------------------------------------------------------------
def wanted_copies(definition: Mapping[str, Any]) -> list[Wanted]:
    """What an entity's fields want, the most important first.

    Unique values come first because nothing else keeps them unique, then the
    parent of a tree, links, and what lists show, filter, name and search.
    """
    fields = {str(field["name"]): field for field in definition["fields"]}
    typed = {
        name: _VALUE_TYPES[field["type"]]
        for name, field in fields.items()
        if field["type"] in _VALUE_TYPES
    }
    wanted = [
        Wanted(name, _UNIQUE, typed[name])
        for name, field in fields.items()
        if field.get("unique") and name in typed
    ]
    ordered = dict.fromkeys(name for name in _by_use(definition, fields) if name in typed)
    return [*wanted, *(Wanted(name, _KINDS[typed[name]], typed[name]) for name in ordered)]


def _by_use(definition: Mapping[str, Any], fields: Mapping[str, Any]) -> Iterator[str]:
    yield str((definition.get("tree") or {}).get("parent", ""))
    yield from (name for name, field in fields.items() if field["type"] == "link")
    for use in ("in_list_view", "in_filter"):
        yield from (name for name, field in fields.items() if field.get(use))
    yield str(definition.get("title_field", ""))
    yield from definition.get("search_fields", [])


def choose_copies(
    wanted: Iterable[Wanted], taken: Mapping[str, str]
) -> tuple[dict[str, Wanted], list[Wanted]]:
    """A free column for each new wish, and the wishes that get none.

    ``taken`` has the field of every column in use; those fields keep theirs.
    """
    free = {
        kind: [column for column in columns if column not in taken]
        for kind, columns in COPY_COLUMNS.items()
    }
    served = {(field, copy_kind(column)) for column, field in taken.items()}
    chosen: dict[str, Wanted] = {}
    without: list[Wanted] = []
    for wish in wanted:
        if (wish.field, wish.kind) in served:
            continue
        if free[wish.kind]:
            chosen[free[wish.kind].pop(0)] = wish
        else:
            without.append(wish)
    return chosen, without


# ---------------------------------------------------------------------------
# What is in a copy
# ---------------------------------------------------------------------------
def copy_sql(copy: Copy, *, tenant: str) -> str:
    """What ``copy`` holds according to ``custom``, for the rows of ``tenant`` (``"$1"``).

    The check compares with it and the background fill stores it.
    """
    return _in_column(copy, custom_value_sql(copy.field, copy.value_type, tenant=tenant))


def _in_column(copy: Copy, value: str) -> str:
    """The typed ``value`` as its column takes it; a text that is too long is left out."""
    if copy.for_unique and copy.value_type == "decimal":
        return f"trim_scale({value})::text"  # 1.50 and 1.5 are the same value
    if copy.for_unique and copy.value_type != "text":
        return f"({value})::text"
    if copy.value_type == "text":
        return f"CASE WHEN length({value}) <= {MAX_TEXT} THEN {value} END"
    return value


class _CopyOf(Expr):
    """The copy of one value that a statement writes into ``custom``."""

    __slots__ = ("copy", "value")

    def __init__(self, copy: Copy, value: Any) -> None:
        self.copy = copy
        self.value = value

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        document = f"{bind(json.dumps({'v': self.value}))}::jsonb"
        return _in_column(self.copy, json_value_sql(document, "v", self.copy.value_type))

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return self.value


# ---------------------------------------------------------------------------
# The one place that fills them
# ---------------------------------------------------------------------------
_LAYOUT_SQL: Final = """
SELECT v.id AS revision, c.column_name, c.fieldname, c.value_type, c.is_complete
  FROM meta.custom_entity e
  JOIN meta.custom_entity_version v
    ON v.tenant_id = e.tenant_id AND v.entity_id = e.id AND v.version = e.applied_version
  LEFT JOIN meta.custom_entity_copy c ON c.tenant_id = e.tenant_id AND c.entity_id = e.id
 WHERE e.tenant_id = $1 AND e.id = $2
 ORDER BY c.column_name
"""


@dataclass(frozen=True, slots=True)
class Layout:
    """What is in use of an entity while its lock is held."""

    revision: UUID | None
    copies: tuple[Copy, ...]


async def lock_layout(connection: Any, *, tenant_id: UUID, entity_id: UUID) -> Layout:
    """The definition and copies of an entity, which stay until the transaction ends.

    Every write holds this lock on the entity, and applying a definition, which
    also makes the copies, takes the opposite one. So once a new copy is there,
    every later write fills it, and the background fill misses none that was still
    under way. The second statement sees what was applied while the first waited.
    """
    await connection.execute(
        "SELECT 1 FROM meta.custom_entity WHERE tenant_id = $1 AND id = $2 FOR KEY SHARE",
        tenant_id,
        entity_id,
    )
    rows = await connection.fetch(_LAYOUT_SQL, tenant_id, entity_id)
    copies = tuple(
        Copy(
            str(row["column_name"]),
            str(row["fieldname"]),
            row["value_type"],
            bool(row["is_complete"]),
        )
        for row in rows
        if row["column_name"] is not None
    )
    return Layout(rows[0]["revision"] if rows else None, copies)


async def fill_copies(event: WriteEvent) -> None:
    """Add the copies of every value that a statement writes into ``custom``."""
    if event.op == "delete" or not isinstance(store_for(event.connection), SqlStore):
        return
    if event.raw:
        raise WriteError(f"{event.table} takes no raw {event.op}: it would miss the copies")
    if event.entity is None or event.tenant_id is None:
        raise WriteError(f"{event.table} is written for one entity of one tenant")
    _refuse_copies(event.table, event.assignments)
    for change in event.changes:
        if change.old is None:
            _refuse_copies(event.table, change.new or {})
    inserts = [change.new for change in event.changes if change.old is None and change.new]
    if not inserts and "custom" not in event.assignments:
        return
    found = await lock_layout(
        event.connection, tenant_id=event.tenant_id, entity_id=event.entity.id
    )
    if event.entity.revision not in (None, found.revision):
        raise _changed_meanwhile(event.entity.key)
    layout = found.copies
    for row in inserts:
        row.update(_copies(layout, _json_object(row.get("custom", {}))))
    if "custom" in event.assignments:
        event.assignments.update(_changed_copies(layout, event.assignments["custom"]))


def _changed_meanwhile(key: str) -> errors.ConflictError:
    """The values were checked against a definition that is no longer in use."""
    return errors.ConflictError(
        f"The definition of {key} changed while this was being saved: load it again and retry",
        code="custom_entity_changed",
        params={"entity": key},
    )


def _refuse_copies(table: str, values: Mapping[str, Any]) -> None:
    by_hand = sorted(values.keys() & _ALL_COLUMNS)
    if by_hand:
        raise WriteError(f"{table}.{by_hand[0]} is a copy: write the value into 'custom'")


_ALL_COLUMNS: Final = frozenset(column for columns in COPY_COLUMNS.values() for column in columns)


def _changed_copies(layout: Sequence[Copy], assigned: Any) -> dict[str, Any]:
    """The copies that go with what an update does to ``custom``; the others stay."""
    if isinstance(assigned, JsonbWithout):
        return {copy.column: None for copy in layout if copy.field == assigned.key}
    if isinstance(assigned, JsonbMerge):
        values = _json_object(assigned.value)
        return _copies([copy for copy in layout if copy.field in values], values)
    if isinstance(assigned, Expr):
        raise WriteError(f"'custom' of a shared table cannot be a {type(assigned).__name__}")
    return _copies(layout, _json_object(assigned))


def _copies(layout: Iterable[Copy], values: Mapping[str, Any]) -> dict[str, Any]:
    return {copy.column: _copied(copy, values.get(copy.field)) for copy in layout}


def _copied(copy: Copy, value: Any) -> _CopyOf | None:
    if value is None:
        return None
    is_long = copy.value_type == "text" and isinstance(value, str) and len(value) > MAX_TEXT
    # A copy in use has every value. One that is still being filled can stay behind:
    # its field is read from ``custom`` until it has them all.
    if is_long and (copy.is_complete or copy.for_unique):
        raise errors.ValidationError(
            f"Invalid value for {copy.field!r}: at most {MAX_TEXT} characters",
            field_errors=[{"field": copy.field, "message": f"at most {MAX_TEXT} characters"}],
        )
    return _CopyOf(copy, value)


def _json_object(value: Any) -> Mapping[str, Any]:
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, Mapping):
        raise WriteError("'custom' holds a JSON object")
    return parsed
