"""Evaluator for the safe expression language (GRAMMAR.md §§3-10).

``evaluate`` parses source text and walks the AST against a context of plain
data (``doc``, ``user``, ``today``). All cross-language semantics live here
and in the TypeScript mirror (``packages/engine-web/src/expressions/``):

- missing keys and traversal through scalars yield ``None`` (never an error);
- ``==``/``!=`` are strict by type (``True == 1`` is ``False``), decimals
  compare by exact numeric value, lists element-wise, records never equal;
- ordering (``<``/``<=``/``>``/``>=``) is defined for decimals, strings, and
  dates only — everything else is ``False``, never an error;
- ``and``/``or``/``not`` use truthiness (§9) and short-circuit.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Final

from erp_core.expressions.errors import ExpressionEvalError
from erp_core.expressions.parser import (
    BinaryNode,
    CallNode,
    CompareNode,
    ExpressionNode,
    InNode,
    ListNode,
    LiteralNode,
    PathNode,
    UnaryNode,
    parse,
)
from erp_core.time_zones import today as current_day

Value = None | bool | Decimal | str | date | list["Value"] | dict[str, "Value"]
"""Values an expression can produce. Records traverse but never compare equal."""

TaggedValue = dict[str, object]
"""JSON-compatible test encoding: ``{"type": ..., "value": ...}`` (see ``to_tagged``)."""

_TODAY_MISSING: Final = object()
"""Sentinel: no ``today`` in the context, take the day in the person's time zone."""

_DATE_FORMAT: Final = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
"""Strict ``YYYY-MM-DD`` accepted by ``date()`` (GRAMMAR.md §7)."""

_MAX_CONTEXT_DEPTH: Final = 100
"""Conversion cap for caller-supplied context data (never from user input)."""

_ORDER_OPS: Final = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
"""Ordering operators applied only to same-type pairs narrowed by ``_order``."""


def evaluate(expression: str, context: Mapping[str, object] | None = None) -> Value:
    """Parse and evaluate ``expression`` against ``context`` (``doc``/``user``/``today``).

    Raises :class:`ExpressionSyntaxError` for bad grammar, :class:`ExpressionEvalError`
    for unknown names/functions, bad arguments, or mistyped context roots.
    """
    return _Evaluator(_build_scope(context)).run(parse(expression))


def is_truthy(value: Value) -> bool:
    """Truthiness used by ``and``/``or``/``not`` and by hosts (GRAMMAR.md §9)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return value != 0
    if isinstance(value, str):
        return len(value) > 0
    if isinstance(value, date):
        return True
    if isinstance(value, list):
        return len(value) > 0
    return True  # records are always truthy


def to_tagged(value: Value) -> TaggedValue:
    """Encode ``value`` as JSON-compatible ``{"type", "value"}`` for vector comparison."""
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean", "value": value}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, str):
        return {"type": "string", "value": value}
    if isinstance(value, date):
        return {"type": "date", "value": value.isoformat()}
    if isinstance(value, list):
        return {"type": "list", "value": [to_tagged(item) for item in value]}
    raise ValueError(f"records cannot be encoded as tagged values: {value!r}")


def _build_scope(context: Mapping[str, object] | None) -> _Scope:
    raw = dict(context) if context is not None else {}
    doc = raw.get("doc", {})
    user = raw.get("user", {})
    if not isinstance(doc, Mapping):
        raise ExpressionEvalError("context 'doc' must be a record", position=None)
    if not isinstance(user, Mapping):
        raise ExpressionEvalError("context 'user' must be a record", position=None)
    return _Scope(
        doc=_to_record(doc, depth=0),
        user=_to_record(user, depth=0),
        today=_resolve_today(raw.get("today", _TODAY_MISSING)),
    )


class _Scope:
    """Converted evaluation context: plain records plus the business date."""

    def __init__(self, *, doc: dict[str, Value], user: dict[str, Value], today: date) -> None:
        self.doc = doc
        self.user = user
        self.today = today


def _resolve_today(raw: object) -> date:
    if raw is _TODAY_MISSING or raw is None:
        return current_day()
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, str):
        return _parse_date(raw, position=None)
    raise ExpressionEvalError(
        f"context 'today' must be a YYYY-MM-DD string or a date, got {raw!r}", position=None
    )


def _to_record(data: Mapping[object, object], *, depth: int) -> dict[str, Value]:
    converted: dict[str, Value] = {}
    for key, item in data.items():
        if not isinstance(key, str):
            raise ExpressionEvalError(
                f"context record keys must be strings, got {key!r}", position=None
            )
        converted[key] = _to_value(item, depth=depth + 1)
    return converted


def _to_value(data: object, *, depth: int) -> Value:
    """Convert caller-supplied context data to expression values (never coerce strings)."""
    if depth > _MAX_CONTEXT_DEPTH:
        raise ExpressionEvalError("context data is nested too deeply", position=None)
    if data is None or isinstance(data, (str, bool)):
        return data
    if isinstance(data, Decimal):
        return data
    if isinstance(data, int):
        return Decimal(data)
    if isinstance(data, float):
        return Decimal(str(data))
    if isinstance(data, date) and not isinstance(data, datetime):
        return data
    if isinstance(data, (list, tuple)):
        return [_to_value(item, depth=depth + 1) for item in data]
    if isinstance(data, Mapping):
        return _to_record(data, depth=depth + 1)
    raise ExpressionEvalError(f"unsupported context value {data!r}", position=None)


def _parse_date(text: str, *, position: int | None) -> date:
    match = _DATE_FORMAT.match(text)
    if match is None:
        raise ExpressionEvalError(f"invalid date {text!r}; expected YYYY-MM-DD", position=position)
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        raise ExpressionEvalError(f"invalid calendar date {text!r}", position=position) from None


class _Evaluator:
    """AST walker. One instance per ``evaluate`` call; holds no user input."""

    def __init__(self, scope: _Scope) -> None:
        self._scope = scope

    def run(self, node: ExpressionNode) -> Value:
        return self._eval(node)

    def _eval(self, node: ExpressionNode) -> Value:
        if isinstance(node, LiteralNode):
            return node.value
        if isinstance(node, ListNode):
            return [self._eval(item) for item in node.items]
        if isinstance(node, PathNode):
            return self._eval_path(node)
        if isinstance(node, UnaryNode):
            return self._eval_unary(node)
        if isinstance(node, BinaryNode):
            return self._eval_binary(node)
        if isinstance(node, CompareNode):
            return self._eval_compare(node)
        if isinstance(node, InNode):
            return self._eval_in(node)
        if isinstance(node, CallNode):
            return self._eval_call(node)
        raise AssertionError(f"unreachable node {node!r}")

    def _eval_path(self, node: PathNode) -> Value:
        root = node.segments[0]
        if root == "doc":
            current: Value = self._scope.doc
        elif root == "user":
            current = self._scope.user
        elif root == "today":
            current = self._scope.today
        else:
            raise ExpressionEvalError(f"unknown name {root!r}", position=node.position)
        for _segment in node.segments[1:]:
            if not isinstance(current, dict):
                return None
            if _segment not in current:
                return None
            current = current[_segment]
        return current

    def _eval_unary(self, node: UnaryNode) -> Value:
        operand = self._eval(node.operand)
        if node.op == "not":
            return not is_truthy(operand)
        if isinstance(operand, Decimal):
            return -operand
        raise ExpressionEvalError(
            f"unary '-' needs a number, got {_kind(operand)}", position=node.position
        )

    def _eval_binary(self, node: BinaryNode) -> bool:
        left = self._eval(node.left)
        if node.op == "and":
            return is_truthy(left) and is_truthy(self._eval(node.right))
        return is_truthy(left) or is_truthy(self._eval(node.right))

    def _eval_compare(self, node: CompareNode) -> bool:
        left = self._eval(node.left)
        right = self._eval(node.right)
        if node.op == "==":
            return _equals(left, right)
        if node.op == "!=":
            return not _equals(left, right)
        return _order(node.op, left, right)

    def _eval_in(self, node: InNode) -> bool:
        left = self._eval(node.left)
        right = self._eval(node.right)
        if not isinstance(right, list):
            raise ExpressionEvalError(
                f"'in' needs a list on the right, got {_kind(right)}", position=node.position
            )
        return any(_equals(left, item) for item in right)

    def _eval_call(self, node: CallNode) -> Value:
        args = [self._eval(arg) for arg in node.args]
        if node.name == "len":
            return _fn_len(args, position=node.position)
        if node.name in ("lower", "upper"):
            return _fn_case(node.name, args, position=node.position)
        if node.name == "today":
            return _fn_today(args, today=self._scope.today, position=node.position)
        if node.name == "date":
            return _fn_date(args, position=node.position)
        if node.name == "contains":
            return _fn_contains(args, position=node.position)
        raise ExpressionEvalError(f"unknown function {node.name!r}", position=node.position)


def _equals(left: Value, right: Value) -> bool:
    """Strict equality: same type compares, mismatched types (and records) do not."""
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, Decimal) and isinstance(right, Decimal):
        return left == right
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, date) and isinstance(right, date):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _equals(a, b) for a, b in zip(left, right, strict=True)
        )
    return False


def _order(op: str, left: Value, right: Value) -> bool:
    """Ordering for decimals, strings, and dates; ``False`` for everything else."""
    compare = _ORDER_OPS[op]
    if isinstance(left, Decimal) and isinstance(right, Decimal):
        return bool(compare(left, right))
    if isinstance(left, str) and isinstance(right, str):
        return bool(compare(left, right))
    if isinstance(left, date) and isinstance(right, date):
        return bool(compare(left, right))
    return False


def _kind(value: Value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, Decimal):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, date):
        return "date"
    if isinstance(value, list):
        return "list"
    return "record"


def _fn_len(args: list[Value], *, position: int) -> Decimal:
    if len(args) != 1:
        raise ExpressionEvalError(f"len() takes 1 argument, got {len(args)}", position=position)
    (target,) = args
    if target is None:
        return Decimal(0)
    if isinstance(target, (str, list)):
        return Decimal(len(target))
    raise ExpressionEvalError(
        f"len() needs a string or list, got {_kind(target)}", position=position
    )


def _fn_case(name: str, args: list[Value], *, position: int) -> str | None:
    if len(args) != 1:
        raise ExpressionEvalError(f"{name}() takes 1 argument, got {len(args)}", position=position)
    (target,) = args
    if target is None:
        return None
    if isinstance(target, str):
        return target.lower() if name == "lower" else target.upper()
    raise ExpressionEvalError(f"{name}() needs a string, got {_kind(target)}", position=position)


def _fn_today(args: list[Value], *, today: date, position: int) -> date:
    if args:
        raise ExpressionEvalError(f"today() takes no arguments, got {len(args)}", position=position)
    return today


def _fn_date(args: list[Value], *, position: int) -> date:
    if len(args) != 1:
        raise ExpressionEvalError(f"date() takes 1 argument, got {len(args)}", position=position)
    (target,) = args
    if isinstance(target, date):
        return target
    if isinstance(target, str):
        return _parse_date(target, position=position)
    raise ExpressionEvalError(
        f"date() needs a YYYY-MM-DD string, got {_kind(target)}", position=position
    )


def _fn_contains(args: list[Value], *, position: int) -> bool:
    if len(args) != 2:
        raise ExpressionEvalError(
            f"contains() takes 2 arguments, got {len(args)}", position=position
        )
    haystack, needle = args
    if haystack is None:
        return False
    if isinstance(haystack, str):
        if needle is None:
            return False
        if not isinstance(needle, str):
            raise ExpressionEvalError(
                f"contains() on a string needs a string needle, got {_kind(needle)}",
                position=position,
            )
        return needle in haystack
    if isinstance(haystack, list):
        return any(_equals(item, needle) for item in haystack)
    raise ExpressionEvalError(
        f"contains() needs a string or list, got {_kind(haystack)}", position=position
    )
