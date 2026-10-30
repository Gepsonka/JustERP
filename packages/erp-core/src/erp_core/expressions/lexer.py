"""Lexer for the safe expression language (``schemas/expressions/GRAMMAR.md`` §2).

Produces a flat token list; the parser (``parser.py``) builds the AST. Anything
outside the fixed token set (``@``, ``$``, ``;``, backticks, ...) fails here
with an :class:`ExpressionSyntaxError` at the offending offset, so untrusted
input never reaches evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final, Literal

from erp_core.expressions.errors import ExpressionSyntaxError

TokenKind = Literal[
    "string",
    "number",
    "name",
    "op",
    "lparen",
    "rparen",
    "lbracket",
    "rbracket",
    "comma",
    "dot",
    "minus",
    "eof",
]
"""Token kinds. Multi-char operators (``==``, ``!=``, ``<=``, ``>=``) are one ``op`` token."""

_COMPARISON_OPS: Final = frozenset({"==", "!=", "<", "<=", ">", ">="})

_ESCAPES: Final = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "t": "\t", "r": "\r"}
"""Escape characters allowed after a backslash inside string literals (§2)."""


@dataclass(frozen=True, slots=True)
class Token:
    """One lexical unit: its kind, raw text, decoded value, and start offset."""

    kind: TokenKind
    text: str
    value: str | Decimal | None
    position: int


def tokenize(expression: str) -> list[Token]:
    """Split ``expression`` into tokens. Raises :class:`ExpressionSyntaxError`.

    ``value`` holds the decoded string for ``string`` tokens, the exact
    :class:`Decimal` for ``number`` tokens, and ``None`` otherwise.
    """
    tokens: list[Token] = []
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if char in " \t\n\r":
            index += 1
        elif char == "(":
            tokens.append(Token("lparen", char, None, index))
            index += 1
        elif char == ")":
            tokens.append(Token("rparen", char, None, index))
            index += 1
        elif char == "[":
            tokens.append(Token("lbracket", char, None, index))
            index += 1
        elif char == "]":
            tokens.append(Token("rbracket", char, None, index))
            index += 1
        elif char == ",":
            tokens.append(Token("comma", char, None, index))
            index += 1
        elif char == ".":
            tokens.append(Token("dot", char, None, index))
            index += 1
        elif char == "-":
            tokens.append(Token("minus", char, None, index))
            index += 1
        elif char in "'\"":
            text, value, index = _read_string(expression, index)
            tokens.append(Token("string", text, value, index - len(text)))
        elif char.isascii() and char.isdigit():
            text, index = _read_number(expression, index)
            tokens.append(
                Token("number", text, _parse_decimal(text, index - len(text)), index - len(text))
            )
        elif char.isascii() and (char.isalpha() or char == "_"):
            text, index = _read_name(expression, index)
            tokens.append(Token("name", text, None, index - len(text)))
        elif char in "=!<>":
            text, index = _read_op(expression, index)
            tokens.append(Token("op", text, None, index - len(text)))
        else:
            raise ExpressionSyntaxError(
                f"unexpected character {char!r} at offset {index}", position=index
            )
    tokens.append(Token("eof", "", None, length))
    return tokens


def _read_string(expression: str, start: int) -> tuple[str, str, int]:
    """Read a quoted literal starting at ``start``; return (raw, decoded, next)."""
    quote = expression[start]
    out: list[str] = []
    index = start + 1
    while index < len(expression):
        char = expression[index]
        if char == quote:
            return expression[start : index + 1], "".join(out), index + 1
        if char == "\\":
            index += 1
            if index >= len(expression):
                break
            escaped = expression[index]
            if escaped not in _ESCAPES:
                raise ExpressionSyntaxError(
                    f"unknown escape '\\{escaped}' at offset {index - 1}", position=index - 1
                )
            out.append(_ESCAPES[escaped])
            index += 1
        else:
            out.append(char)
            index += 1
    raise ExpressionSyntaxError(f"unterminated string starting at offset {start}", position=start)


def _read_number(expression: str, start: int) -> tuple[str, int]:
    """Read an unsigned decimal literal; the sign is unary minus in the parser."""
    index = start
    while index < len(expression) and expression[index].isascii() and expression[index].isdigit():
        index += 1
    if index < len(expression) and expression[index] == ".":
        index += 1
        while (
            index < len(expression) and expression[index].isascii() and expression[index].isdigit()
        ):
            index += 1
    if index < len(expression) and expression[index] in "eE":
        lookahead = index + 1
        if lookahead < len(expression) and expression[lookahead] in "+-":
            lookahead += 1
        if (
            lookahead < len(expression)
            and expression[lookahead].isascii()
            and expression[lookahead].isdigit()
        ):
            index = lookahead + 1
            while (
                index < len(expression)
                and expression[index].isascii()
                and expression[index].isdigit()
            ):
                index += 1
    return expression[start:index], index


def _read_name(expression: str, start: int) -> tuple[str, int]:
    index = start
    while (
        index < len(expression)
        and expression[index].isascii()
        and (expression[index].isalnum() or expression[index] == "_")
    ):
        index += 1
    return expression[start:index], index


def _read_op(expression: str, start: int) -> tuple[str, int]:
    two = expression[start : start + 2]
    if two in _COMPARISON_OPS:
        return two, start + 2
    char = expression[start]
    if char in "<>":
        return char, start + 1
    raise ExpressionSyntaxError(
        f"unexpected operator {char!r} at offset {start} (did you mean '=='?)",
        position=start,
    )


def _parse_decimal(text: str, position: int) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ExpressionSyntaxError(
            f"invalid number {text!r} at offset {position}", position=position
        ) from None
