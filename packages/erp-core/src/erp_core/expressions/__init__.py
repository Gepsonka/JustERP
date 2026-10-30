"""Safe expression language for ``depends_on``, workflow conditions, and automation rules.

Parsed by a hand-written recursive-descent parser — never ``eval``'d.
See ``schemas/expressions/GRAMMAR.md`` for the grammar and semantics, and
``schemas/expressions/vectors.json`` for the conformance vectors both the
Python and TypeScript implementations must pass.

Basic use::

    from erp_core.expressions import evaluate

    evaluate("doc.grand_total > 100000", {"doc": {"grand_total": 250_000}})
    # True
"""

from __future__ import annotations

from erp_core.expressions.errors import (
    ExpressionError,
    ExpressionEvalError,
    ExpressionSyntaxError,
)
from erp_core.expressions.evaluator import TaggedValue, Value, evaluate, is_truthy, to_tagged
from erp_core.expressions.lexer import Token, tokenize
from erp_core.expressions.parser import (
    MAX_DEPTH,
    MAX_EXPRESSION_LENGTH,
    MAX_LIST_ITEMS,
    BinaryNode,
    CallNode,
    CompareNode,
    ComparisonOp,
    ExpressionNode,
    InNode,
    ListNode,
    LiteralNode,
    PathNode,
    UnaryNode,
    parse,
)

__all__ = [
    "MAX_DEPTH",
    "MAX_EXPRESSION_LENGTH",
    "MAX_LIST_ITEMS",
    "BinaryNode",
    "CallNode",
    "CompareNode",
    "ComparisonOp",
    "ExpressionError",
    "ExpressionEvalError",
    "ExpressionNode",
    "ExpressionSyntaxError",
    "InNode",
    "ListNode",
    "LiteralNode",
    "PathNode",
    "TaggedValue",
    "Token",
    "UnaryNode",
    "Value",
    "evaluate",
    "is_truthy",
    "parse",
    "to_tagged",
    "tokenize",
]
