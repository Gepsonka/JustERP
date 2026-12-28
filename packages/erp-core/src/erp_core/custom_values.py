"""The one place that reads a custom field's JSON value as a value of its type.

Tenants share tables, and the same custom field can be a number for one tenant
and a text for another. A cast that meets another tenant's text fails the whole
statement and names the text in the error (issue #474). A ``WHERE tenant_id``
beside it does not prevent that: Postgres promises no order for the conditions,
and rechecks whole pages when a bitmap scan runs out of ``work_mem``.

So the tenant is part of the expression, ``CASE WHEN tenant_id = ... THEN
JSON_VALUE(...) END``: ``CASE`` evaluates it only for the tenant's own rows.
Filters, links, aggregates and the custom-field indexes all build it here, which
also lets Postgres match an index to a query. The tenant SQL guard
(:mod:`erp_core.data.tenant_sql`) finds the usual casts made any other way.

A value of the tenant's own that does not fit the field's type counts as empty,
in SQL (``JSON_VALUE`` gives ``NULL`` where ``CAST`` fails) and in every record
that is read (:func:`fitting_values`). It should not be there, because a field
keeps its type as long as records have a value (issue #482), but one that is
must not fail a list for everybody. It stays stored as it is.

The driver sends the first and the last day a ``date`` can be in Python as
``-infinity`` and ``infinity``, and a column of a table holds them so. The SQL here
gives the same for ``0001-01-01`` and ``9999-12-31``, or no filter, page or report
would find the days that people write for "until further notice".
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ColumnClause, ColumnElement

if TYPE_CHECKING:
    from erp_core.filters import FieldType

__all__ = [
    "custom_value",
    "custom_value_sql",
    "default_problem",
    "fitting_values",
    "json_value_sql",
]

_POSTGRES: Final[Dialect] = postgresql.dialect()  # type: ignore[no-untyped-call]

#: The SQL type of each value type; a text value needs no cast.
_SQL_TYPES: Final[dict[FieldType, sa.types.TypeEngine[Any]]] = {
    "int": sa.BigInteger(),
    "decimal": sa.Numeric(),
    "boolean": sa.Boolean(),
    "date": sa.Date(),
    "datetime": sa.DateTime(timezone=True),
    "time": sa.Time(),
    "uuid": sa.Uuid(),
}

#: Leaves out what Postgres reads as a value of the type and an answer cannot
#: hold: "NaN", "infinity" and numbers beyond a JSON number; "now", "infinity"
#: and years before 1 or after 9999 as dates, however they are written, so only
#: the ISO forms pass, and none that another time zone moves out of these years;
#: 24 o'clock, and "1234.50" as a time.
_DAY: Final = "^([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})"
_ONLY: Final[dict[FieldType, str]] = {
    "decimal": ".number() ? (@.abs() < 1e300)",
    "date": f' ? (@ like_regex "{_DAY}$")',
    "datetime": f' ? (@ >= "0002" && @ < "9999-12-31T"'
    f' && @ like_regex "{_DAY}([T ][0-9:.,+-]+Z?)?$")',
    "time": ' ? (@ < "24" && @ like_regex "^..:")',
}

#: The days the driver knows by another name, with that name.
_ENDLESS: Final = (("0001-01-01", "-infinity"), ("9999-12-31", "infinity"))

_KEY: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def custom_value(
    key: str,
    fieldtype: FieldType,
    *,
    tenant: ColumnElement[Any],
    table: str | None = None,
    as_days: bool = False,
) -> ColumnElement[Any]:
    """The value of custom field ``key`` in the rows of ``tenant``, NULL in all others.

    A stored value that does not fit the type is NULL too. A text is the bare
    extraction, for every row: anything fits. ``table`` is the table's name or
    alias in the statement, an identifier the caller has checked. ``as_days`` leaves
    the first and the last day days, for a calendar; date columns have them as infinity.
    """
    if _KEY.fullmatch(key) is None:
        raise ValueError(f"invalid custom field name {key!r}")
    custom: ColumnClause[Any] = sa.column("custom")
    owner: ColumnClause[Any] = sa.column("tenant_id", sa.Uuid)
    if table is not None:
        sa.table(table, custom, owner)  # qualifies both columns
    if fieldtype == "text":
        return custom.op("->>")(sa.literal(key))
    argument = custom.op(",")(sa.literal_column(_path(key, fieldtype)))
    value: ColumnElement[Any] = sa.func.JSON_VALUE(argument, type_=_SQL_TYPES[fieldtype])
    if fieldtype == "date" and not as_days:
        days = {_day(day): _day(name) for day, name in _ENDLESS}
        value = sa.case(days, value=value, else_=value)
    return sa.case((owner == tenant, value))


def _day(text: str) -> ColumnElement[Any]:
    return sa.literal_column(f"DATE '{text}'", sa.Date())


def _path(key: str, fieldtype: FieldType) -> str:
    """What ``JSON_VALUE`` takes after the document: the path to the value, and its type."""
    returning = _SQL_TYPES[fieldtype].compile(dialect=_POSTGRES)
    return f"'strict $.\"{key}\"{_ONLY.get(fieldtype, '')}' RETURNING {returning}"


def json_value_sql(document: str, key: str, fieldtype: FieldType) -> str:
    """The value under ``key`` of the JSON that the SQL ``document`` is, like :func:`custom_value`.

    For a document the statement brings itself, which is of one tenant anyway.
    """
    if _KEY.fullmatch(key) is None:
        raise ValueError(f"invalid custom field name {key!r}")
    if fieldtype == "text":
        return f"({document} ->> '{key}')"
    value = f"JSON_VALUE({document}, {_path(key, fieldtype)})"
    if fieldtype != "date":
        return value
    days = " ".join(f"WHEN DATE '{day}' THEN DATE '{name}'" for day, name in _ENDLESS)
    return f"(CASE {value} {days} ELSE {value} END)"


def custom_value_sql(
    key: str,
    fieldtype: FieldType,
    *,
    tenant: str | UUID,
    table: str | None = None,
    as_days: bool = False,
) -> str:
    """:func:`custom_value` as SQL text, in parentheses.

    ``tenant`` is the placeholder the statement binds the tenant to (``"$1"``),
    or the id itself for a statement without parameters, such as an index.
    """
    owner = sa.literal(tenant, sa.Uuid) if isinstance(tenant, UUID) else sa.literal_column(tenant)
    value = custom_value(key, fieldtype, tenant=owner, table=table, as_days=as_days)
    compiled = value.compile(dialect=_POSTGRES, compile_kwargs={"literal_binds": True})
    return f"({compiled})"


_FLAGS: Final = {
    **dict.fromkeys(("true", "yes", "on", "1"), True),
    **dict.fromkeys(("false", "no", "off", "0"), False),
}


def _number(value: Any) -> Any:
    fits = not isinstance(value, bool) and abs(Decimal(str(value))) < Decimal("1e300")
    return value if fits else None


def _whole(value: Any) -> Any:
    fits = not isinstance(value, bool) and -(2**63) <= int(str(value)) < 2**63
    return value if fits else None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _clock(text: str) -> time:
    if text[2:3] != ":":  # Python reads "12.5" as a time
        raise ValueError("no time of day")
    return time.fromisoformat(text)


def _if_parsed(parse: Callable[[str], Any]) -> Callable[[Any], Any]:
    def checked(value: Any) -> Any:
        parse(str(value))
        return value

    return checked


#: A stored value as a field type shows it. ``None``, an ``ArithmeticError`` or a
#: ``ValueError`` means that it does not fit. The types not listed take any value.
_READ: Final[dict[str, Callable[[Any], Any]]] = {
    **dict.fromkeys(("data", "text", "long_text", "rich_text", "select"), _text),
    **dict.fromkeys(("decimal", "currency", "percent", "quantity"), _number),
    "int": _whole,
    "check": lambda value: _FLAGS.get(str(value).lower()),
    "date": _if_parsed(date.fromisoformat),
    "datetime": _if_parsed(datetime.fromisoformat),
    "time": _if_parsed(_clock),
    "link": _if_parsed(UUID),
}


def _fitting(value: Any, fieldtype: str) -> Any:
    read = _READ.get(fieldtype)
    if value is None or read is None:
        return value
    try:
        return read(value)
    except (ArithmeticError, ValueError):
        return None


#: A default is written by the administrator, so it is held to the exact JSON
#: shape of the type, not to everything a stored value can be read from.
_TEXT_DEFAULTS: Final = frozenset(
    {"data", "text", "long_text", "rich_text", "select", "dynamic_link"}
)
_NO_DEFAULT: Final = frozenset({"attachment", "image", "table", "computed"})
#: The JSON type of the other defaults; dates, times and links are written as text.
_DEFAULT_SHAPES: Final[dict[str, type | tuple[type, ...]]] = {
    "check": bool,
    "int": int,
    **dict.fromkeys(("decimal", "currency", "percent", "quantity"), (int, float, str, Decimal)),
    **dict.fromkeys(("date", "datetime", "time", "link"), str),
}


def _default_fits(fieldtype: str, value: Any) -> bool:
    if fieldtype in _TEXT_DEFAULTS:
        return isinstance(value, str)
    if fieldtype == "multi_select":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    shape = _DEFAULT_SHAPES.get(fieldtype)
    if shape is None:
        return True  # json takes anything
    return isinstance(value, shape) and _fitting(value, fieldtype) is not None


def default_problem(fieldtype: str, value: Any, choices: Sequence[str] = ()) -> str | None:
    """Why ``value`` cannot be the default of a field of this type; ``None`` if it can.

    ``None`` as the value means that there is no default. ``choices`` are
    those of a select field.
    """
    if value is None:
        return None
    if fieldtype in _NO_DEFAULT:
        return f"a {fieldtype} field takes no default"
    if (isinstance(value, bool) and fieldtype not in ("check", "json")) or not _default_fits(
        fieldtype, value
    ):
        return f"{value!r} is not a value of a {fieldtype} field"
    if choices and fieldtype in ("select", "multi_select"):
        for item in value if isinstance(value, list) else [value]:
            if item not in choices:
                return f"{item!r} is not one of the choices"
    return None


def fitting_values(custom: Mapping[str, Any], fieldtypes: Mapping[str, str]) -> dict[str, Any]:
    """The custom values of one record as its fields show them.

    ``fieldtypes`` gives the metadata type of each field. A value that does not
    fit the type is ``None``, and a text field shows any value as its text, like
    the filters have it. Values of no field stay as they are.
    """
    return {
        key: _fitting(value, fieldtypes[key]) if key in fieldtypes else value
        for key, value in custom.items()
    }
