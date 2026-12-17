"""Audit rows as the old ``audit.log_change`` trigger built them (issue #357).

Helpers of :mod:`erp_core.kernel.audit`: an audit row per changed row, its
``diff`` rendered as Postgres' ``to_jsonb`` renders the row (``json`` and
``jsonb`` columns nested, numbers exact, timestamps in ISO form, ``bytea`` as
hex text), and the per-table cache of column types that rendering
needs (asyncpg returns ``json``/``jsonb`` values as text, like ``text``
columns, so only the catalogue tells them apart).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core.data import RowChange
from erp_core.data.writes.rowstore import SqlStore, store_for

__all__ = [
    "audit_row",
    "column_names",
    "forget_column_types",
    "json_columns",
    "quote_ident",
]

#: Columns an update may change without leaving an audit row.
_BOOKKEEPING: Final = frozenset({"modified_at", "modified_by", "version"})

_JSON_TYPES: Final = ("json", "jsonb")


# ---------------------------------------------------------------------------
# Audit rows
# ---------------------------------------------------------------------------
def audit_row(
    table: str,
    change: RowChange,
    json_columns: frozenset[str],
    redact: frozenset[str],
) -> tuple[UUID, dict[str, Any]] | None:
    """The audit row for one change and its tenant (``None``: nothing to log)."""
    row = change.new if change.new is not None else change.old
    if row is None:
        return None
    tenant = _uuid(row.get("tenant_id"))
    if tenant is None:
        return None  # a global catalogue row: nothing attributable
    if change.old is None:
        action = "insert"
        diff: dict[str, Any] = _rendered(row, json_columns, redact)
    elif change.new is None:
        action = "delete"
        diff = _rendered(row, json_columns, redact)
    else:
        action = "update"
        diff = _update_diff(change.old, change.new, json_columns, redact)
        if not diff:
            return None
    return tenant, {
        "entity": table,
        "document_id": _uuid(row.get("id")),
        "action": action,
        "diff": _dumps(diff),
    }


def _update_diff(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    json_columns: frozenset[str],
    redact: frozenset[str],
) -> dict[str, Any]:
    """``{column: {"old", "new"}}`` over the changed non-bookkeeping columns."""
    diff: dict[str, Any] = {}
    for column, value in new.items():
        if column in _BOOKKEEPING or column in redact:
            continue
        before = old.get(column)
        is_json = column in json_columns
        if _same(before, value, is_json=is_json):
            continue
        diff[column] = {
            "old": _column_value(before, is_json=is_json),
            "new": _column_value(value, is_json=is_json),
        }
    return diff


def _same(before: Any, after: Any, *, is_json: bool) -> bool:
    """``IS NOT DISTINCT FROM`` on the jsonb renderings of two stored values."""
    if is_json and isinstance(before, str) and isinstance(after, str):
        return bool(_typed(_parse(before)) == _typed(_parse(after)))
    return bool(before == after)


def _parse(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def _typed(value: Any) -> Any:
    """A parsed JSON value compared as ``jsonb`` compares: ``true`` is no ``1``."""
    if isinstance(value, bool) or value is None:
        return ("literal", value)
    if isinstance(value, dict):
        return ("object", {key: _typed(item) for key, item in value.items()})
    if isinstance(value, list):
        return ("array", [_typed(item) for item in value])
    return ("number", value) if isinstance(value, int | Decimal) else ("text", value)


def _rendered(
    row: Mapping[str, Any], json_columns: frozenset[str], redact: frozenset[str]
) -> dict[str, Any]:
    return {
        column: _column_value(value, is_json=column in json_columns)
        for column, value in row.items()
        if column not in redact
    }


def _uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Rendering values as to_jsonb does
# ---------------------------------------------------------------------------
class _RawJson:
    """Already-serialized JSON (a stored json/jsonb value, an exact number)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


def _column_value(value: Any, *, is_json: bool) -> Any:
    """A stored column value as ``to_jsonb`` renders it (json/jsonb arrive as text)."""
    if is_json and isinstance(value, str):
        return _RawJson(value)
    return _jsonable(value)


def _jsonable(value: Any) -> Any:
    """``value`` as ``to_jsonb`` renders it, ready for :func:`_dumps`."""
    if value is None or isinstance(value, bool | int | str):
        return value
    for kind, render in _RENDERERS:
        if isinstance(value, kind):
            return render(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return [_jsonable(item) for item in value]
    return str(value)


def _float(value: float) -> Any:
    if math.isfinite(value):
        return value
    if math.isnan(value):
        return "NaN"
    return "Infinity" if value > 0 else "-Infinity"


def _decimal(value: Decimal) -> Any:
    """A numeric as exact JSON number text, keeping its scale (``10.50``)."""
    return _RawJson(format(value, "f")) if value.is_finite() else str(value)


def _bytes(value: bytes | bytearray | memoryview) -> str:
    return "\\x" + bytes(value).hex()


def _iso(value: datetime) -> str:
    """ISO 8601 as Postgres prints it: trailing zero fractions trimmed."""
    text = value.isoformat()
    if value.microsecond:
        head, dot, rest = text.partition(".")
        digits = rest[:6].rstrip("0")
        text = f"{head}{dot}{digits}{rest[6:]}"
    return text


#: Scalar renderers in match order (``datetime`` before its base ``date``).
_RENDERERS: Final[tuple[tuple[type | tuple[type, ...], Callable[[Any], Any]], ...]] = (
    (float, _float),
    (Decimal, _decimal),
    (datetime, _iso),
    ((date, time), lambda value: value.isoformat()),
    ((timedelta, UUID), str),
    ((bytes, bytearray, memoryview), _bytes),
)


def _dumps(value: Any) -> str:
    """Serialize a :func:`_jsonable` tree (raw parts are spliced verbatim)."""
    if isinstance(value, _RawJson):
        return value.text
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(f"{json.dumps(key)}: {_dumps(item)}" for key, item in value.items())
            + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_dumps(item) for item in value) + "]"
    return json.dumps(value)


# ---------------------------------------------------------------------------
# Column types (only json/jsonb matter: asyncpg returns them as text)
# ---------------------------------------------------------------------------
_column_types: dict[str, tuple[frozenset[str], frozenset[str]]] = {}


def forget_column_types(table: str | None = None) -> None:
    """Drop the cached column types (of ``table``, or of all): after DDL."""
    if table is None:
        _column_types.clear()
    else:
        _column_types.pop(table, None)


async def json_columns(connection: Any, table: str, changes: Sequence[RowChange]) -> frozenset[str]:
    """The json/jsonb columns of ``table`` (read once; again when a column is new)."""
    if not isinstance(store_for(connection), SqlStore):
        return frozenset()  # the in-memory double stores Python values
    seen = {
        column for change in changes for row in (change.old, change.new) if row for column in row
    }
    cached = _column_types.get(table)
    if cached is None or not seen <= cached[0]:
        rows = await connection.fetch(
            "SELECT a.attname, format_type(a.atttypid, NULL) AS type_name"
            " FROM pg_catalog.pg_attribute a"
            " WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped",
            ".".join(quote_ident(part) for part in table.split(".", 1)),
        )
        names = frozenset(str(row["attname"]) for row in rows)
        json_names = frozenset(
            str(row["attname"]) for row in rows if str(row["type_name"]) in _JSON_TYPES
        )
        cached = (names, json_names)
        _column_types[table] = cached
    return cached[1]


def quote_ident(name: str) -> str:
    """``name`` as a quoted SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


def column_names(table: str) -> frozenset[str]:
    """The columns of ``table`` as last read by :func:`json_columns` (empty if never)."""
    cached = _column_types.get(table)
    return cached[0] if cached is not None else frozenset()
