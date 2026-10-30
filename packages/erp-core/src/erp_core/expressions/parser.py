"""Recursive-descent parser for the safe expression language (GRAMMAR.md §2).

``parse`` turns source text into a closed AST of literals, paths, whitelisted
calls, and pure operators. Nesting (parens, lists, calls, ``not``, unary
minus) is capped by ``MAX_DEPTH``; oversized inputs fail with
:class:`ExpressionSyntaxError` before any evaluation happens.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from erp_core.expressions.errors import ExpressionSyntaxError
from erp_core.expressions.lexer import Token, tokenize

MAX_EXPRESSION_LENGTH: Final = 1000
"""Longest accepted expression in characters (GRAMMAR.md §11)."""

MAX_DEPTH: Final = 20
"""Maximum nesting of parens, lists, calls, ``not``, and unary minus (§11)."""

MAX_LIST_ITEMS: Final = 100
"""Maximum items in one list literal (§11)."""

ComparisonOp = Literal["==", "!=", "<", "<=", ">", ">="]
"""Comparison operators (§6); chaining (``1 < 2 < 3``) is a syntax error."""

FUNCTION_NAMES: Final = frozenset({"len", "lower", "upper", "today", "date", "contains"})
"""Whitelisted callables (§7). Unknown names parse but fail at evaluation."""

KEYWORDS: Final = frozenset({"and", "or", "not", "in", "true", "false", "null"})
"""Reserved words: never valid as path segments or function names."""

ROOT_NAMES: Final = frozenset({"doc", "user", "today"})
"""Valid path roots (§5). Other roots parse but fail at evaluation."""


@dataclass(frozen=True, slots=True)
class LiteralNode:
    """A string, decimal, boolean, or null literal."""

    value: str | Decimal | bool | None
    position: int


@dataclass(frozen=True, slots=True)
class ListNode:
    """A list literal; item count capped at ``MAX_LIST_ITEMS``."""

    items: tuple[ExpressionNode, ...]
    position: int


@dataclass(frozen=True, slots=True)
class PathNode:
    """A dotted path from a root (``doc.status``). Underscore segments rejected."""

    segments: tuple[str, ...]
    position: int


@dataclass(frozen=True, slots=True)
class CallNode:
    """A call to a bare function name; unknown names fail at evaluation."""

    name: str
    args: tuple[ExpressionNode, ...]
    position: int


@dataclass(frozen=True, slots=True)
class UnaryNode:
    """Unary minus (``-``) or ``not``."""

    op: Literal["-", "not"]
    operand: ExpressionNode
    position: int


@dataclass(frozen=True, slots=True)
class BinaryNode:
    """``and`` / ``or`` (boolean result, short-circuiting)."""

    op: Literal["and", "or"]
    left: ExpressionNode
    right: ExpressionNode
    position: int


@dataclass(frozen=True, slots=True)
class CompareNode:
    """A single comparison (``==``, ``!=``, ``<``, ``<=``, ``>``, ``>=``)."""

    op: ComparisonOp
    left: ExpressionNode
    right: ExpressionNode
    position: int


@dataclass(frozen=True, slots=True)
class InNode:
    """Membership test (``x in [..]``); the right side must evaluate to a list."""

    left: ExpressionNode
    right: ExpressionNode
    position: int


ExpressionNode = (
    LiteralNode | ListNode | PathNode | CallNode | UnaryNode | BinaryNode | CompareNode | InNode
)
"""Closed AST: every executable shape the grammar allows."""


def parse(expression: str) -> ExpressionNode:
    """Parse ``expression`` into an AST. Raises :class:`ExpressionSyntaxError`.

    Rejects over-length input, empty input, trailing tokens, and nesting past
    ``MAX_DEPTH``. Positions are character offsets into ``expression``.
    """
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ExpressionSyntaxError(
            f"expression is {len(expression)} characters; the maximum is {MAX_EXPRESSION_LENGTH}",
            position=0,
        )
    parser = _Parser(tokenize(expression))
    node = parser.parse_expression(depth=0)
    extra = parser.peek()
    if extra.kind != "eof":
        raise ExpressionSyntaxError(
            f"unexpected {extra.text!r} at offset {extra.position}; "
            "expected the end of the expression",
            position=extra.position,
        )
    return node


class _Parser:
    """One-pass recursive-descent parser over a token list (lowest precedence first)."""

    def __init__(self, tokens: list[Token]) -> None:
        self._tokens = tokens
        self._index = 0

    def parse_expression(self, *, depth: int) -> ExpressionNode:
        return self._parse_or(depth=depth)

    def peek(self) -> Token:
        return self._tokens[self._index]

    def _next(self) -> Token:
        token = self._tokens[self._index]
        self._index += 1
        return token

    def _expect(self, kind: str, *, what: str) -> Token:
        token = self._next()
        if token.kind != kind:
            raise ExpressionSyntaxError(
                f"expected {what} at offset {token.position}, found {token.text!r}",
                position=token.position,
            )
        return token

    def _parse_or(self, *, depth: int) -> ExpressionNode:
        node = self._parse_and(depth=depth)
        while self.peek().kind == "name" and self.peek().text == "or":
            op = self._next()
            node = BinaryNode("or", node, self._parse_and(depth=depth), op.position)
        return node

    def _parse_and(self, *, depth: int) -> ExpressionNode:
        node = self._parse_not(depth=depth)
        while self.peek().kind == "name" and self.peek().text == "and":
            op = self._next()
            node = BinaryNode("and", node, self._parse_not(depth=depth), op.position)
        return node

    def _parse_not(self, *, depth: int) -> ExpressionNode:
        token = self.peek()
        if token.kind == "name" and token.text == "not":
            self._next()
            self._check_depth(token.position, depth=depth)
            return UnaryNode("not", self._parse_not(depth=depth + 1), token.position)
        return self._parse_cmp_or_in(depth=depth)

    def _parse_cmp_or_in(self, *, depth: int) -> ExpressionNode:
        """One comparison level: a single ``in`` or comparison op at most.

        Chained operators (``1 < 2 < 3``, ``1 in [1] == true``) leave the
        second operator unconsumed, so :func:`parse` rejects them as trailing
        input. Operands are full unary expressions, so parenthesized
        comparisons still nest (``(a == b) == c``).
        """
        left = self._parse_unary(depth=depth)
        token = self.peek()
        if token.kind == "name" and token.text == "in":
            self._next()
            return InNode(left, self._parse_unary(depth=depth), token.position)
        if token.kind == "op":
            if token.text not in ("==", "!=", "<", "<=", ">", ">="):
                raise ExpressionSyntaxError(
                    f"unsupported operator {token.text!r} at offset {token.position}",
                    position=token.position,
                )
            self._next()
            op: ComparisonOp = token.text  # type: ignore[assignment]
            return CompareNode(op, left, self._parse_unary(depth=depth), token.position)
        return left

    def _parse_unary(self, *, depth: int) -> ExpressionNode:
        token = self.peek()
        if token.kind == "minus":
            self._next()
            self._check_depth(token.position, depth=depth)
            return UnaryNode("-", self._parse_unary(depth=depth + 1), token.position)
        return self._parse_primary(depth=depth)

    def _parse_primary(self, *, depth: int) -> ExpressionNode:
        token = self.peek()
        if token.kind == "lparen":
            self._next()
            self._check_depth(token.position, depth=depth)
            node = self._parse_or(depth=depth + 1)
            self._expect("rparen", what="')'")
            return node
        if token.kind == "lbracket":
            return self._parse_list(depth=depth)
        if token.kind == "string":
            self._next()
            value = token.value
            assert isinstance(value, str)
            return LiteralNode(value, token.position)
        if token.kind == "number":
            self._next()
            value = token.value
            assert isinstance(value, Decimal)
            return LiteralNode(value, token.position)
        if token.kind == "name":
            return self._parse_name_or_call(depth=depth)
        raise ExpressionSyntaxError(
            f"unexpected {token.text!r} at offset {token.position}; expected a value, name, or '('",
            position=token.position,
        )

    def _parse_name_or_call(self, *, depth: int) -> ExpressionNode:
        token = self._next()
        assert token.kind == "name"
        if token.text in ("true", "false", "null"):
            if self.peek().kind == "lparen":
                raise ExpressionSyntaxError(
                    f"unexpected '(' at offset {self.peek().position}; "
                    f"{token.text!r} is a literal, not a function",
                    position=self.peek().position,
                )
            value = {"true": True, "false": False, "null": None}[token.text]
            return LiteralNode(value, token.position)
        if token.text in ("and", "or", "not", "in"):
            raise ExpressionSyntaxError(
                f"unexpected keyword {token.text!r} at offset {token.position}",
                position=token.position,
            )
        if token.text.startswith("_"):
            raise ExpressionSyntaxError(
                f"private name {token.text!r} is not allowed at offset {token.position}",
                position=token.position,
            )
        if self.peek().kind == "lparen":
            return self._parse_call(name=token.text, position=token.position, depth=depth)
        return self._parse_path(first=token.text, position=token.position)

    def _parse_call(self, *, name: str, position: int, depth: int) -> CallNode:
        self._next()  # consume '('
        self._check_depth(position, depth=depth)
        args: list[ExpressionNode] = []
        if self.peek().kind != "rparen":
            args.append(self._parse_or(depth=depth + 1))
            while self.peek().kind == "comma":
                self._next()
                args.append(self._parse_or(depth=depth + 1))
        self._expect("rparen", what="')' or ','")
        return CallNode(name, tuple(args), position)

    def _parse_list(self, *, depth: int) -> ListNode:
        bracket = self._next()
        self._check_depth(bracket.position, depth=depth)
        items: list[ExpressionNode] = []
        if self.peek().kind != "rbracket":
            items.append(self._parse_or(depth=depth + 1))
            while self.peek().kind == "comma":
                self._next()
                items.append(self._parse_or(depth=depth + 1))
        self._expect("rbracket", what="']' or ','")
        if len(items) > MAX_LIST_ITEMS:
            raise ExpressionSyntaxError(
                f"list has {len(items)} items; the maximum is {MAX_LIST_ITEMS}",
                position=bracket.position,
            )
        return ListNode(tuple(items), bracket.position)

    def _parse_path(self, *, first: str, position: int) -> PathNode:
        segments = [first]
        while self.peek().kind == "dot":
            self._next()
            segment = self._expect("name", what="a field name after '.'")
            segments.append(segment.text)
        for name in segments:
            if name.startswith("_"):
                raise ExpressionSyntaxError(
                    f"private access {name!r} is not allowed at offset {position}",
                    position=position,
                )
            if name in KEYWORDS:
                raise ExpressionSyntaxError(
                    f"keyword {name!r} cannot be a field name (offset {position})",
                    position=position,
                )
        return PathNode(tuple(segments), position)

    @staticmethod
    def _check_depth(position: int, *, depth: int) -> None:
        if depth >= MAX_DEPTH:
            raise ExpressionSyntaxError(
                f"expression nesting exceeds the maximum depth of {MAX_DEPTH}",
                position=position,
            )
