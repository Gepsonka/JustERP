"""Values and predicates of the write API: a closed set, never caller SQL.

Every class renders its own SQL (:meth:`Expr.render`, :meth:`Predicate.render`)
and evaluates itself in memory (:meth:`Expr.evaluate`,
:meth:`Predicate.matches`) for the double of :mod:`erp_core.testing`, so the
two stay side by side. Evaluation follows SQL: arithmetic on ``NULL`` is
``NULL``, and a comparison with ``NULL`` matches nothing (three-valued logic).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, ClassVar, Final, override
from uuid import UUID

__all__ = [
    "NOW",
    "AddExcluded",
    "Append",
    "Cast",
    "Coalesce",
    "Column",
    "Excluded",
    "Expr",
    "In",
    "InRows",
    "Increment",
    "JsonbMerge",
    "JsonbWithout",
    "Like",
    "Lt",
    "Ne",
    "NotIn",
    "Now",
    "NowMinus",
    "NowPlus",
    "Predicate",
    "Where",
    "WhereKey",
    "WriteError",
    "row_matches",
]

_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

#: Types an explicit :class:`Cast` may name.
_CAST_TYPES: Final = frozenset(
    {
        "bigint",
        "boolean",
        "date",
        "integer",
        "interval",
        "jsonb",
        "numeric",
        "smallint",
        "text",
        "text[]",
        "time",
        "timestamptz",
        "uuid",
        "uuid[]",
    }
)


class WriteError(RuntimeError):
    """A write the layer refuses to build (a programming error, never user input)."""


def identifier(kind: str, value: str) -> str:
    """``value`` if it is a plain SQL identifier; :class:`WriteError` otherwise."""
    if not isinstance(value, str) or _IDENTIFIER.match(value) is None:
        raise WriteError(f"invalid SQL identifier for {kind}: {value!r}")
    return value


class Binder:
    """Collects bound parameters and hands out their ``$n`` placeholders."""

    __slots__ = ("params",)

    def __init__(self) -> None:
        self.params: list[Any] = []

    def __call__(self, value: Any) -> str:
        self.params.append(value)
        return f"${len(self.params)}"


def _norm(value: Any) -> Any:
    """Compare UUIDs with their text form, as Postgres compares a bound text."""
    return str(value) if isinstance(value, UUID) else value


# ---------------------------------------------------------------------------
# Value expressions
# ---------------------------------------------------------------------------
class Expr:
    """A value the layer renders as SQL instead of binding it as is.

    ``render`` gets the column being assigned and the qualifier of its table
    (``'"schema"."table".'`` inside ``ON CONFLICT DO UPDATE``, where a bare
    column would be ambiguous with ``EXCLUDED``; empty elsewhere).
    ``evaluate`` is the in-memory equivalent: ``current`` is the row before
    the write (empty for an insert), ``proposed`` the row proposed for
    insertion (``EXCLUDED``), ``now`` the transaction time.
    """

    __slots__ = ()

    #: Where the expression may appear: "insert", "update", "upsert".
    allowed: ClassVar[frozenset[str]] = frozenset({"insert", "update", "upsert"})
    #: Whether it may be the right-hand side of a predicate (``Lt(NOW)``).
    operand: ClassVar[bool] = False

    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        """SQL for the value of ``column``."""
        raise NotImplementedError

    def evaluate(
        self,
        column: str,
        current: Mapping[str, Any],
        proposed: Mapping[str, Any],
        now: datetime,
    ) -> Any:
        """The value of ``column`` after the write, computed in memory."""
        raise NotImplementedError

    def columns(self) -> tuple[str, ...]:
        """Other columns the expression reads (validated against the table)."""
        return ()

    def _state(self) -> tuple[Any, ...]:
        names: tuple[str, ...] = tuple(self.__slots__)
        return tuple(getattr(self, name) for name in names)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Expr)
            and type(self) is type(other)
            and self._state() == other._state()
        )

    def __hash__(self) -> int:
        return hash((type(self), *self._state()))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(map(repr, self._state()))})"


def _ref(column: str, qualifier: str) -> str:
    return f'{qualifier}"{column}"'


def _operand_sql(value: Any, bind: Binder) -> str:
    """A comparison or ``COALESCE`` operand: a column, a time, or a bound value."""
    return value.render("", bind) if isinstance(value, Expr) else bind(value)


def _operand_value(value: Any, row: Mapping[str, Any], now: datetime) -> Any:
    return value.evaluate("", row, {}, now) if isinstance(value, Expr) else value


def _operand_columns(value: Any) -> tuple[str, ...]:
    return value.columns() if isinstance(value, Expr) else ()


class Now(Expr):
    """``now()``: the transaction timestamp (also a predicate operand)."""

    __slots__ = ()
    operand = True

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return "now()"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return now


class NowPlus(Expr):
    """``now() + $n::interval``: a time after the transaction time."""

    __slots__ = ("delta",)
    operand = True

    def __init__(self, delta: timedelta) -> None:
        self.delta = delta

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"now() + {bind(self.delta)}::interval"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return now + self.delta


class NowMinus(Expr):
    """``now() - $n::interval``: a time before the transaction time."""

    __slots__ = ("delta",)
    operand = True

    def __init__(self, delta: timedelta) -> None:
        self.delta = delta

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"now() - {bind(self.delta)}::interval"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return now - self.delta


class Cast(Expr):
    """A bound value with an explicit type: ``$n::type`` (not converted in memory)."""

    __slots__ = ("type", "value")

    def __init__(self, value: Any, type_: str) -> None:
        if type_ not in _CAST_TYPES:
            raise WriteError(f"unsupported cast type {type_!r}")
        self.value = value
        self.type = type_

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"{bind(self.value)}::{self.type}"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return self.value


class Increment(Expr):
    """``column + $n``: add to the current value (``NULL`` stays ``NULL``)."""

    __slots__ = ("by",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, by: Any = 1) -> None:
        self.by = by

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"{_ref(column, qualifier)} + {bind(self.by)}"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        value = current.get(column)
        return None if value is None or self.by is None else value + self.by


def _jsonb_text(value: Any) -> str:
    """``value`` as Postgres prints a ``jsonb`` (keys by length, then bytes)."""

    def canonical(item: Any) -> Any:
        if isinstance(item, Mapping):
            keys = sorted(item, key=lambda key: (len(key.encode()), key.encode()))
            return {key: canonical(item[key]) for key in keys}
        if isinstance(item, list):
            return [canonical(element) for element in item]
        return item

    return json.dumps(canonical(value))


class JsonbMerge(Expr):
    """``COALESCE(column, '{}') || $n::jsonb``: merge keys into a JSON object."""

    __slots__ = ("value",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, value: Mapping[str, Any] | str) -> None:
        self.value = value if isinstance(value, str) else json.dumps(dict(value), default=str)

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"COALESCE({_ref(column, qualifier)}, '{{}}'::jsonb) || {bind(self.value)}::jsonb"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        value = current.get(column)
        base = json.loads(value) if isinstance(value, str) else dict(value or {})
        return _jsonb_text({**base, **json.loads(self.value)})


class JsonbWithout(Expr):
    """``column - $n::text``: take a key out of a JSON object."""

    __slots__ = ("key",)
    allowed = frozenset({"update"})

    def __init__(self, key: str) -> None:
        self.key = key

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"{_ref(column, qualifier)} - {bind(self.key)}::text"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        value = current.get(column)
        if value is None:
            return None
        base = json.loads(value) if isinstance(value, str) else value
        return _jsonb_text({key: item for key, item in base.items() if key != self.key})


class Excluded(Expr):
    """``EXCLUDED.column``: the value proposed for insertion (upsert updates)."""

    __slots__ = ()
    allowed = frozenset({"upsert"})

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f'EXCLUDED."{column}"'

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return proposed.get(column)


class AddExcluded(Expr):
    """``column + EXCLUDED.column``: accumulate on conflict (``NULL`` stays ``NULL``)."""

    __slots__ = ()
    allowed = frozenset({"upsert"})

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f'{_ref(column, qualifier)} + EXCLUDED."{column}"'

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        value, added = current.get(column), proposed.get(column)
        return None if value is None or added is None else value + added


class Column(Expr):
    """Another column of the same row: ``SET a = b`` or ``WHERE a < b``."""

    __slots__ = ("name",)
    allowed = frozenset({"update", "upsert"})
    operand = True

    def __init__(self, name: str) -> None:
        self.name = identifier("column", name)

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return _ref(self.name, qualifier)

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return current.get(self.name)

    @override
    def columns(self) -> tuple[str, ...]:
        return (self.name,)


class Append(Expr):
    """``COALESCE(column, '') || $n``: append to a text column."""

    __slots__ = ("text",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, text: str) -> None:
        self.text = text

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        return f"COALESCE({_ref(column, qualifier)}, '') || {bind(self.text)}"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        return None if self.text is None else (current.get(column) or "") + self.text


class Coalesce(Expr):
    """``COALESCE(column, value)``: keep the current value, else set ``value``.

    ``value`` is a bound value, :data:`NOW`, :class:`NowPlus`,
    :class:`NowMinus` or a :class:`Column` (``{"attached_at": Coalesce(NOW)}``).
    """

    __slots__ = ("value",)
    allowed = frozenset({"update", "upsert"})

    def __init__(self, value: Any) -> None:
        if isinstance(value, Expr) and not value.operand:
            raise WriteError(f"Coalesce takes a value, NOW or a Column, not {value!r}")
        self.value = value

    @override
    def render(self, column: str, bind: Binder, qualifier: str = "") -> str:
        value = (
            self.value.render(column, bind, qualifier)
            if isinstance(self.value, Column)
            else _operand_sql(self.value, bind)
        )
        return f"COALESCE({_ref(column, qualifier)}, {value})"

    @override
    def evaluate(
        self, column: str, current: Mapping[str, Any], proposed: Mapping[str, Any], now: datetime
    ) -> Any:
        value = current.get(column)
        return value if value is not None else _operand_value(self.value, current, now)

    @override
    def columns(self) -> tuple[str, ...]:
        return _operand_columns(self.value)


#: The shared instance of :class:`Now`.
NOW: Final = Now()


# ---------------------------------------------------------------------------
# Predicates
# ---------------------------------------------------------------------------
#: A ``WHERE`` key: one column, or a tuple of columns for :class:`InRows`.
type WhereKey = str | tuple[str, ...]

#: A ``WHERE``: column to value (``=``; ``None`` is ``IS NULL``) or predicate.
#: Keys are :data:`WhereKey` (a column, or a column tuple for :class:`InRows`),
#: checked at runtime: the key type stays open because ``Mapping`` keys are
#: invariant, so ``{("a", "b"): InRows(...)}`` would not fit a narrower type.
type Where = Mapping[Any, Any]


class Predicate:
    """A ``WHERE`` comparison on one column (or a column tuple, :class:`InRows`).

    ``render`` gets the quoted column; ``matches`` gets its current value
    (a tuple of values for :class:`InRows`) and the whole row, for column
    operands. The operand is a bound value, :data:`NOW`, :class:`NowPlus`,
    :class:`NowMinus` or a :class:`Column` of the same row.
    """

    __slots__ = ("value",)
    operator: ClassVar[str] = "="

    def __init__(self, value: Any) -> None:
        if isinstance(value, Expr) and not value.operand:
            raise WriteError(f"{value!r} cannot be compared against")
        self.value = value

    def render(self, column: str, bind: Binder) -> str:
        """SQL for the comparison on ``column`` (already quoted)."""
        return f"{column} {self.operator} {_operand_sql(self.value, bind)}"

    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        """Whether ``current`` passes, in memory (``NULL`` never does)."""
        raise NotImplementedError

    def columns(self) -> tuple[str, ...]:
        """Other columns the predicate reads (validated against the table)."""
        return _operand_columns(self.value)

    def _operand(self, row: Mapping[str, Any], now: datetime) -> Any:
        return _operand_value(self.value, row, now)

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and self.value == getattr(other, "value", None)

    def __hash__(self) -> int:
        return hash((type(self), repr(self.value)))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.value!r})"


def _like(current: str, pattern: str) -> bool:
    regex = "".join(
        ".*" if char == "%" else "." if char == "_" else re.escape(char) for char in pattern
    )
    return re.fullmatch(regex, current, re.DOTALL) is not None


class Like(Predicate):
    """``column LIKE $n`` (``%`` and ``_`` are the caller's wildcards)."""

    __slots__ = ()
    operator = "LIKE"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        pattern = self._operand(row, now)
        return isinstance(current, str) and isinstance(pattern, str) and _like(current, pattern)


class Lt(Predicate):
    """``column < operand`` (a value, :data:`NOW`, :class:`NowMinus`, a :class:`Column`)."""

    __slots__ = ()
    operator = "<"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        other = self._operand(row, now)
        return current is not None and other is not None and bool(current < other)


class Ne(Predicate):
    """``column IS DISTINCT FROM operand`` (``Ne(None)`` is ``IS NOT NULL``)."""

    __slots__ = ()

    @override
    def render(self, column: str, bind: Binder) -> str:
        if self.value is None:
            return f"{column} IS NOT NULL"
        return f"{column} IS DISTINCT FROM {_operand_sql(self.value, bind)}"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        return bool(_norm(current) != _norm(self._operand(row, now)))


class In(Predicate):
    """``column = ANY($n)``: the value is one of a list of values.

    Takes values only (no :class:`Column` or :data:`NOW`); a ``NULL`` column
    or list item never matches.
    """

    __slots__ = ()

    def __init__(self, values: Iterable[Any]) -> None:
        items = list(values)
        if any(isinstance(item, Expr) for item in items):
            raise WriteError(f"{type(self).__name__} takes a list of values")
        super().__init__(items)

    @override
    def render(self, column: str, bind: Binder) -> str:
        return f"{column} = ANY({bind(self.value)})"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        return current is not None and _norm(current) in {
            _norm(item) for item in self.value if item is not None
        }


class NotIn(In):
    """``NOT (column = ANY($n))``: the value is none of a list of values.

    SQL semantics: a ``NULL`` column matches nothing, and neither does any
    row once the list holds a ``NULL``.
    """

    __slots__ = ()

    @override
    def render(self, column: str, bind: Binder) -> str:
        return f"NOT ({column} = ANY({bind(self.value)}))"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        if current is None or any(item is None for item in self.value):
            return False
        return _norm(current) not in {_norm(item) for item in self.value}


class InRows(Predicate):
    """``(a, b) IN (($1, $2), ...)``: a composite key is one of a list of tuples.

    Keyed by a tuple of columns: ``where={("entity_key", "fieldname"):
    InRows([("sales.Order", "status"), ...])}``. Each tuple has one value per
    column; an empty list matches nothing, and so does a tuple with a
    ``NULL``. Values are bound one by one (two parameters per pair).
    """

    __slots__ = ()

    def __init__(self, rows: Iterable[Sequence[Any]]) -> None:
        tuples = [tuple(row) for row in rows]
        if len({len(row) for row in tuples}) > 1:
            raise WriteError("InRows takes tuples of one width")
        super().__init__(tuples)

    def check_width(self, width: int) -> None:
        """Refuse tuples that do not have one value per keyed column."""
        if self.value and len(self.value[0]) != width:
            raise WriteError(f"InRows keyed by {width} columns got {len(self.value[0])}-tuples")

    @override
    def render(self, column: str, bind: Binder) -> str:
        if not self.value:
            return "FALSE"
        tuples = ", ".join("(" + ", ".join(bind(item) for item in row) + ")" for row in self.value)
        return f"{column} IN ({tuples})"

    @override
    def matches(self, current: Any, row: Mapping[str, Any], now: datetime) -> bool:
        if current is None or any(item is None for item in current):
            return False
        wanted = tuple(_norm(item) for item in current)
        return any(
            wanted == tuple(_norm(item) for item in candidate)
            for candidate in self.value
            if None not in candidate
        )


def _current(row: Mapping[str, Any], key: WhereKey) -> Any:
    return tuple(row.get(name) for name in key) if isinstance(key, tuple) else row.get(key)


def row_matches(row: Mapping[str, Any], where: Where, now: datetime) -> bool:
    """Whether ``row`` satisfies every entry of ``where`` (SQL ``NULL`` rules)."""
    for key, wanted in where.items():
        current = _current(row, key)
        if isinstance(wanted, Predicate):
            if not wanted.matches(current, row, now):
                return False
        elif wanted is None:
            if current is not None:
                return False
        elif current is None or _norm(current) != _norm(wanted):
            return False
    return True
