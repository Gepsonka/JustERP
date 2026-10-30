"""Unit tests for the safe expression language: grammar edges, limits, and security.

Shared behavior across both implementations lives in ``test_expression_vectors.py``;
this file covers Python-side specifics (AST shape, exact positions, boundary
limits, and safety properties).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from erp_core.errors import ValidationError
from erp_core.expressions import (
    MAX_DEPTH,
    MAX_EXPRESSION_LENGTH,
    MAX_LIST_ITEMS,
    ExpressionEvalError,
    ExpressionSyntaxError,
    evaluate,
    is_truthy,
    parse,
    to_tagged,
)
from erp_core.expressions.parser import BinaryNode, CallNode, CompareNode, LiteralNode, PathNode


def test_literal_parses_to_exact_decimal() -> None:
    node = parse("1000.50")

    assert isinstance(node, LiteralNode)
    assert node.value == Decimal("1000.50")
    assert node.position == 0


def test_path_parses_to_segments() -> None:
    node = parse("doc.customer.tier")

    assert isinstance(node, PathNode)
    assert node.segments == ("doc", "customer", "tier")


def test_call_parses_to_name_and_args() -> None:
    node = parse("contains(doc.status, 'Bill')")

    assert isinstance(node, CallNode)
    assert node.name == "contains"
    assert len(node.args) == 2


def test_precedence_and_binds_tighter_than_or() -> None:
    node = parse("true or true and false")

    assert isinstance(node, BinaryNode)
    assert node.op == "or"
    assert isinstance(node.right, BinaryNode)
    assert node.right.op == "and"


def test_not_binds_looser_than_comparison() -> None:
    assert evaluate("not true == false", {}) is True


def test_syntax_error_carries_offset() -> None:
    with pytest.raises(ExpressionSyntaxError) as caught:
        parse("1 @ 2")

    assert caught.value.position == 2


def test_unterminated_string_reports_quote_offset() -> None:
    with pytest.raises(ExpressionSyntaxError) as caught:
        parse("   'abc")

    assert caught.value.position == 3


def test_unexpected_end_reports_input_length() -> None:
    with pytest.raises(ExpressionSyntaxError) as caught:
        parse("(1 == 1")

    assert caught.value.position == len("(1 == 1")


def test_eval_error_carries_node_offset() -> None:
    with pytest.raises(ExpressionEvalError) as caught:
        evaluate("1 == 1 and frobnicate(1) == 1", {})

    assert caught.value.position == len("1 == 1 and ")


def test_exact_length_limit_parses() -> None:
    expression = "'" + "a" * (MAX_EXPRESSION_LENGTH - 2) + "'"

    assert len(expression) == MAX_EXPRESSION_LENGTH
    assert evaluate(expression, {}) == "a" * (MAX_EXPRESSION_LENGTH - 2)


def test_over_length_rejected_at_zero() -> None:
    with pytest.raises(ExpressionSyntaxError) as caught:
        evaluate("'" + "a" * (MAX_EXPRESSION_LENGTH - 1) + "'", {})

    assert caught.value.position == 0


@pytest.mark.parametrize("nesting", [MAX_DEPTH - 1, MAX_DEPTH])
def test_depth_boundary_parses(nesting: int) -> None:
    assert evaluate("(" * nesting + "1" + ")" * nesting, {}) == Decimal(1)


def test_depth_boundary_plus_one_rejected() -> None:
    with pytest.raises(ExpressionSyntaxError):
        parse("(" * (MAX_DEPTH + 1) + "1" + ")" * (MAX_DEPTH + 1))


def test_max_list_items_parses() -> None:
    assert evaluate(f"len([{', '.join(['1'] * MAX_LIST_ITEMS)}])", {}) == Decimal(MAX_LIST_ITEMS)


def test_expression_errors_map_to_400() -> None:
    assert issubclass(ExpressionSyntaxError, ValidationError)
    assert issubclass(ExpressionEvalError, ValidationError)


def test_no_eval_of_dunder_attributes() -> None:
    with pytest.raises((ExpressionSyntaxError, ExpressionEvalError)):
        evaluate("().__class__ == 1", {})


def test_underscore_root_rejected() -> None:
    with pytest.raises(ExpressionSyntaxError):
        evaluate("__import__('os') == 1", {})


def test_unknown_root_is_eval_error_not_key_error() -> None:
    with pytest.raises(ExpressionEvalError, match="unknown name"):
        evaluate("session.user == 1", {})


def test_float_context_converts_exactly() -> None:
    assert evaluate("doc.x == 0.1", {"doc": {"x": 0.1}}) is True


def test_int_context_becomes_decimal() -> None:
    assert evaluate("doc.qty == 3", {"doc": {"qty": 3}}) is True


def test_context_today_accepts_date_object() -> None:
    assert evaluate("today == date('2026-10-30')", {"today": date(2026, 10, 30)}) is True


def test_context_today_rejects_garbage() -> None:
    with pytest.raises(ExpressionEvalError):
        evaluate("today() == today", {"today": "tomorrow"})


def test_context_doc_must_be_record() -> None:
    with pytest.raises(ExpressionEvalError):
        evaluate("doc == null", {"doc": [1]})


def test_today_falls_back_to_system_date() -> None:
    assert isinstance(evaluate("today()", {}), date)


def test_compare_node_holds_single_operator() -> None:
    node = parse("doc.a == 1")

    assert isinstance(node, CompareNode)
    assert node.op == "=="


def test_to_tagged_rejects_records() -> None:
    with pytest.raises(ValueError):
        to_tagged({"a": Decimal(1)})


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (None, False),
        (True, True),
        (False, False),
        (Decimal("0"), False),
        (Decimal("0.00"), False),
        (Decimal("0.01"), True),
        ("", False),
        ("x", True),
        ([], False),
        ([None], True),
    ],
)
def test_is_truthy_table(given: Any, expected: bool) -> None:
    assert is_truthy(given) is expected


def test_dates_are_truthy() -> None:
    assert is_truthy(date(2026, 1, 1)) is True
