"""Filter DSL v0: JSON filters compiled to parameterized SQL.

The generic API (``ARCHITECTURE.md`` §12) accepts JSON filters such as::

    {"and": [
        {"field": "status", "op": "in", "value": ["To Deliver", "To Bill"]},
        {"field": "grand_total", "op": ">=", "value": 1000},
        {"field": "custom.delivery_window", "op": "=", "value": "morning"},
    ]}

Security model (§23: "no raw SQL from users"):

- Field names are **whitelisted**. Every ``field`` in the JSON must exist in the
  ``fields`` mapping passed to :func:`compile_filter`. User input is only ever
  used as a dictionary key; it is never rendered into SQL.
- Physical column names and JSONB keys come from the :class:`FilterField` spec
  (built from metadata, not from the request) and must be valid SQL identifiers.
- Values always travel as bound parameters. Use :func:`compile_to_sql` to see
  the ``(SQL, params)`` split.
- Size limits (:data:`MAX_DEPTH`, :data:`MAX_CONDITIONS`, :data:`MAX_IN_VALUES`)
  reject denial-of-service payloads with :class:`FilterError` (HTTP 400),
  never with a server error.

This module is independent of the metadata compiler (#15) and the generic API
(#10): those tickets will build the ``fields`` mapping from entity metadata.
The ``fieldtype`` values below are the storage-relevant types #15 will map onto:

- ``text``: data, text, long_text, rich_text, select
- ``int``: int
- ``decimal``: decimal, currency, percent, quantity
- ``boolean``: check
- ``date`` / ``datetime`` / ``time``: date, datetime, time
- ``uuid``: link, attachment, image (compared by exact id)

Out of scope for v0 (each raises a clear :class:`FilterError` on use):

- ``descendant_of`` (tree entities). Dot-path link joins such as
  ``customer.loyalty_tier`` are resolved by the API layer (issue #25), which
  compiles each join target with an aliased field spec; a dotted name passed
  to :func:`compile_filter` directly is still rejected (only ``custom.*``
  dotted names work here, because they address the tenant ``custom`` JSONB
  column, not a join).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ColumnElement

from erp_core.errors import ValidationError

FieldType = Literal["text", "int", "decimal", "boolean", "date", "datetime", "time", "uuid"]
"""Value types the DSL can compare (storage-relevant subset of metadata types)."""

Operator = Literal[
    "=",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "not_in",
    "like",
    "is_null",
    "between",
    "descendant_of",
]
"""Operators accepted by the JSON syntax; ``descendant_of`` always fails with a v0 message."""

SUPPORTED_OPERATORS: Final = (
    "=",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "not_in",
    "like",
    "is_null",
    "between",
)
"""Operators v0 compiles (§12 minus ``descendant_of``, which needs tree support)."""

CoercedValue = str | int | Decimal | bool | date | datetime | time | UUID
"""Python values the compiler binds as parameters (``Decimal``, never ``float``)."""

_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_INT_LITERAL: Final = re.compile(r"^[+-]?[0-9]+$")

MAX_DEPTH: Final = 8
"""Maximum ``and``/``or`` nesting depth (the top-level filter is depth 0)."""

MAX_CONDITIONS: Final = 100
"""Maximum leaf conditions in one filter."""

MAX_IN_VALUES: Final = 500
"""Maximum values in one ``in``/``not_in`` list."""

_POSTGRES_DIALECT: Final[Dialect] = sa.create_engine("postgresql+asyncpg://").dialect
"""Production dialect used only to render SQL text (never connects)."""


class FilterError(ValidationError):
    """A filter the engine refuses to compile; the API maps this to HTTP 400."""


@dataclass(frozen=True, slots=True)
class FilterField:
    """One filterable field: public name, physical storage, and value type.

    Column-backed field: ``FilterField(name="status", column="status")``.
    Custom JSONB field: ``FilterField(name="custom.loyalty_tier",
    column="custom", custom_key="loyalty_tier")``.

    ``column``/``custom_key`` are validated as SQL identifiers at construction
    (a programmer error fails fast here, not at request time).

    ``table_alias`` renders the field against a joined table (issue #25): the
    API layer compiles link-join targets with an alias such as ``"j0"`` so
    the same whitelist and casts apply inside ``EXISTS`` subqueries. Direct
    dotted field names are still rejected by :func:`compile_filter`; the API
    layer resolves dot paths into aliased field specs before compiling.
    """

    name: str
    column: str
    fieldtype: FieldType = "text"
    custom_key: str | None = None
    table_alias: str | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("FilterField name must be a non-empty string")
        _check_identifier("column", self.column)
        if self.custom_key is not None:
            _check_identifier("custom_key", self.custom_key)
        if self.table_alias is not None:
            _check_identifier("table_alias", self.table_alias)
        if self.fieldtype not in (
            "text",
            "int",
            "decimal",
            "boolean",
            "date",
            "datetime",
            "time",
            "uuid",
        ):
            raise ValueError(f"FilterField {self.name!r} has unknown fieldtype {self.fieldtype!r}")


def _check_identifier(kind: str, value: object) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.match(value):
        raise ValueError(f"FilterField {kind} must be a SQL identifier, got {value!r}")


def compile_filter(
    filter: Mapping[str, Any] | None, *, fields: Mapping[str, FilterField]
) -> ColumnElement[bool] | None:
    """Compile parsed JSON ``filter`` into a SQLAlchemy predicate.

    Returns ``None`` when ``filter`` is ``None`` (no WHERE clause). Compose the
    result into ``select().where(...)``; SQLAlchemy binds every value as a
    parameter at execution. Raises :class:`FilterError` on any user error:
    unknown field, bad operator, mistyped value, v0 out-of-scope syntax, or a
    size limit (:data:`MAX_DEPTH`, :data:`MAX_CONDITIONS`, :data:`MAX_IN_VALUES`).
    """
    if filter is None:
        return None
    return _compile_node(filter, fields=fields, path="$", depth=0, budget=_Budget())


def compile_to_sql(fragment: ColumnElement[bool]) -> tuple[str, dict[str, Any]]:
    """Render a compiled predicate to ``(PostgreSQL SQL, bound parameters)``.

    The SQL text holds only placeholders; user values are in the params dict.
    For tests, logging, and non-SQLAlchemy executors.
    """
    compiled = fragment.compile(
        dialect=_POSTGRES_DIALECT, compile_kwargs={"render_postcompile": True}
    )
    return str(compiled), dict(compiled.params)


class _Budget:
    """Per-compile budget: leaf conditions seen so far."""

    def __init__(self) -> None:
        self.conditions = 0


def _compile_node(
    node: object, *, fields: Mapping[str, FilterField], path: str, depth: int, budget: _Budget
) -> ColumnElement[bool]:
    if depth > MAX_DEPTH:
        raise FilterError(f"{path}: filter nesting exceeds maximum depth of {MAX_DEPTH}", path=path)
    if not isinstance(node, Mapping):
        raise FilterError(f"{path}: filter must be a JSON object", path=path)
    keys = set(node.keys())
    if keys == {"and"} or keys == {"or"}:
        keyword = "and" if "and" in node else "or"
        children = node[keyword]
        if not isinstance(children, list) or not children:
            raise FilterError(f"{path}.{keyword}: must be a non-empty list of filters", path=path)
        parts = [
            _compile_node(
                child,
                fields=fields,
                path=f"{path}.{keyword}[{index}]",
                depth=depth + 1,
                budget=budget,
            )
            for index, child in enumerate(children)
        ]
        return sa.and_(*parts) if keyword == "and" else sa.or_(*parts)
    if "field" in node:
        extra = keys - {"field", "op", "value"}
        if extra:
            raise FilterError(
                f"{path}: unexpected keys {sorted(extra)}; a condition needs only field/op/value",
                path=path,
            )
        return _compile_condition(
            field_name=node["field"],
            op=node.get("op"),
            value=node.get("value"),
            fields=fields,
            path=path,
            budget=budget,
        )
    raise FilterError(
        f'{path}: filter must be {{"and": [...]}}/{{"or": [...]}} '
        'or a {"field": ..., "op": ..., "value": ...} condition',
        path=path,
    )


def _compile_condition(
    *,
    field_name: object,
    op: object,
    value: Any,
    fields: Mapping[str, FilterField],
    path: str,
    budget: _Budget,
) -> ColumnElement[bool]:
    budget.conditions += 1
    if budget.conditions > MAX_CONDITIONS:
        raise FilterError(f"{path}: too many conditions (at most {MAX_CONDITIONS})", path=path)
    if not isinstance(field_name, str) or not field_name:
        raise FilterError(f"{path}.field: must be a non-empty string", path=path)
    field = fields.get(field_name)
    if field is None:
        if "." in field_name:
            raise FilterError(
                f"{path}.field: unknown field {field_name!r}; "
                "dot-path link joins are not supported in filter v0 "
                "(only custom.* fields declared in the field spec)",
                path=path,
            )
        raise FilterError(f"{path}.field: unknown field {field_name!r}", path=path)
    if op == "descendant_of":
        raise FilterError(f"{path}.op: 'descendant_of' is not supported in filter v0", path=path)
    if not isinstance(op, str) or op not in SUPPORTED_OPERATORS:
        raise FilterError(
            f"{path}.op: unsupported operator {op!r}; supported: {', '.join(SUPPORTED_OPERATORS)}",
            path=path,
        )
    target = _target_expression(field)
    if op == "is_null":
        return _compile_is_null(target, value, path)
    if op == "in":
        return target.in_(_coerce_list(op, value, field, path))
    if op == "not_in":
        return target.not_in(_coerce_list(op, value, field, path))
    if op == "between":
        low, high = _coerce_between(value, field, path)
        return target.between(low, high)
    if op == "like":
        return _compile_like(target, value, field, path)
    return _compare(target, op, _coerce_scalar(value, field, f"{path}.value"))


def _target_expression(field: FilterField) -> ColumnElement[Any]:
    """SQL expression for a field: bare column, or ``custom ->> 'key'`` cast.

    With ``table_alias`` the expression renders against the joined table
    (``"j0"."status"``, ``j0.custom ->> 'key'``); otherwise the base table.
    """
    if field.table_alias is None:
        if field.custom_key is None:
            return sa.column(field.column)
        text = sa.column(field.column).op("->>")(sa.literal(field.custom_key))
        return _cast_custom_text(text, field)
    aliased_table = sa.table(field.table_alias, sa.column(field.column))
    aliased_column = aliased_table.c[field.column]
    if field.custom_key is None:
        return aliased_column
    text = aliased_column.op("->>")(sa.literal(field.custom_key))
    return _cast_custom_text(text, field)


def _cast_custom_text(text: ColumnElement[Any], field: FilterField) -> ColumnElement[Any]:
    """Cast JSONB-extracted text to the custom field's storage type (§6.5)."""
    if field.fieldtype == "text":
        return text
    if field.fieldtype == "int":
        return text.cast(sa.BigInteger())
    if field.fieldtype == "decimal":
        return text.cast(sa.Numeric())
    if field.fieldtype == "boolean":
        return text.cast(sa.Boolean())
    if field.fieldtype == "date":
        return text.cast(sa.Date())
    if field.fieldtype == "datetime":
        return text.cast(sa.DateTime(timezone=True))
    if field.fieldtype == "time":
        return text.cast(sa.Time())
    if field.fieldtype == "uuid":
        return text.cast(sa.Uuid())
    raise AssertionError(f"unreachable fieldtype {field.fieldtype!r}")


def _compare(target: ColumnElement[Any], op: str, value: CoercedValue) -> ColumnElement[bool]:
    if op == "=":
        return target == value
    if op == "!=":
        return target != value
    if op == "<":
        return target < value
    if op == "<=":
        return target <= value
    if op == ">":
        return target > value
    if op == ">=":
        return target >= value
    raise AssertionError(f"unreachable comparator {op!r}")


def _compile_is_null(target: ColumnElement[Any], value: Any, path: str) -> ColumnElement[bool]:
    if value is None or value is True:
        return target.is_(None)
    if value is False:
        return target.is_not(None)
    raise FilterError(
        f"{path}.value: is_null needs true, false, or no value, got {value!r}",
        path=path,
    )


def _compile_like(
    target: ColumnElement[Any], value: Any, field: FilterField, path: str
) -> ColumnElement[bool]:
    if field.fieldtype != "text":
        raise FilterError(
            f"{path}.op: 'like' needs a text field, field {field.name!r} is {field.fieldtype}",
            path=path,
        )
    if not isinstance(value, str):
        raise FilterError(f"{path}.value: like needs a text pattern", path=path)
    return target.like(value)


def _coerce_list(op: str, value: Any, field: FilterField, path: str) -> list[CoercedValue]:
    if not isinstance(value, (list, tuple)) or not value:
        raise FilterError(f"{path}.value: {op} needs a non-empty list of values", path=path)
    if len(value) > MAX_IN_VALUES:
        raise FilterError(
            f"{path}.value: {op} accepts at most {MAX_IN_VALUES} values (got {len(value)})",
            path=path,
        )
    return [
        _coerce_scalar(item, field, f"{path}.value[{index}]") for index, item in enumerate(value)
    ]


def _coerce_between(value: Any, field: FilterField, path: str) -> tuple[CoercedValue, CoercedValue]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise FilterError(f"{path}.value: between needs exactly two values [low, high]", path=path)
    return (
        _coerce_scalar(value[0], field, f"{path}.value[0]"),
        _coerce_scalar(value[1], field, f"{path}.value[1]"),
    )


def _coerce_scalar(value: Any, field: FilterField, label: str) -> CoercedValue:
    """Coerce a JSON value to the field's bind type; anything else is a 400."""
    path = label.rsplit(".value", 1)[0]
    if field.fieldtype == "text":
        if not isinstance(value, str):
            raise FilterError(f"{label}: expected text for {field.name!r}", path=path)
        return value
    if field.fieldtype == "uuid":
        if not isinstance(value, str):
            raise FilterError(f"{label}: expected a UUID string", path=path)
        try:
            return UUID(value)
        except (ValueError, AttributeError, TypeError):
            raise FilterError(f"{label}: invalid UUID {value!r}", path=path) from None
    if field.fieldtype == "int":
        if isinstance(value, bool):
            raise FilterError(f"{label}: expected an integer", path=path)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and _INT_LITERAL.match(value):
            return int(value)
        raise FilterError(f"{label}: expected an integer, got {value!r}", path=path)
    if field.fieldtype == "decimal":
        return _coerce_decimal(value, field, label, path)
    if field.fieldtype == "boolean":
        if type(value) is not bool:
            raise FilterError(f"{label}: expected true or false", path=path)
        return value
    if field.fieldtype == "date":
        if isinstance(value, datetime):
            raise FilterError(f"{label}: expected an ISO date, got a datetime", path=path)
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                raise FilterError(f"{label}: invalid ISO date {value!r}", path=path) from None
        raise FilterError(f"{label}: expected an ISO date, got {value!r}", path=path)
    if field.fieldtype == "datetime":
        return _coerce_datetime(value, label, path)
    return _coerce_time(value, label, path)


def _coerce_decimal(value: Any, field: FilterField, label: str, path: str) -> Decimal:
    """Money/quantity values bind as ``Decimal``; floats convert via ``str``."""
    if isinstance(value, bool):
        raise FilterError(f"{label}: expected a number for {field.name!r}", path=path)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FilterError(f"{label}: non-finite numbers are rejected", path=path)
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            raise FilterError(f"{label}: invalid number {value!r}", path=path) from None
    raise FilterError(f"{label}: expected a number, got {value!r}", path=path)


def _coerce_datetime(value: Any, label: str, path: str) -> datetime:
    """Naive datetimes are assumed UTC (engine stores tz-aware only)."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise FilterError(f"{label}: invalid ISO datetime {value!r}", path=path) from None
    else:
        raise FilterError(f"{label}: expected an ISO datetime, got {value!r}", path=path)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _coerce_time(value: Any, label: str, path: str) -> time:
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        try:
            return time.fromisoformat(value)
        except ValueError:
            raise FilterError(f"{label}: invalid ISO time {value!r}", path=path) from None
    raise FilterError(f"{label}: expected an ISO time, got {value!r}", path=path)
