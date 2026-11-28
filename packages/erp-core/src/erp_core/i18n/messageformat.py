"""ICU MessageFormat subset shared by the API and the web app (issue #254).

Both sides implement the same grammar so one ``vectors.json`` file pins
them: simple interpolation (``{name}``), ``plural`` (explicit ``=N``
matches, CLDR categories, ``offset:N``, ``#``), ``selectordinal``,
``select``, and ``number``/``date``/``time`` with an optional style. The
web side uses the reference implementation (``intl-messageformat``); this
module is the Python twin, backed by Babel (CLDR) for plurals and number
formats. Anything outside the subset raises :class:`MessageFormatError`
at parse time so unsupported patterns fail loudly in tests, never
silently in production.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from erp_core.i18n import formats as _formats

__all__ = ["MessageFormatError", "analyze_message", "analyze_message_details", "format_message"]


#: Plural/select branches may nest this deep; real messages nest two or three levels. A hostile or
#: broken message fails with a MessageFormatError instead of a stack overflow.
MAX_NESTING = 16


class MessageFormatError(ValueError):
    """A message pattern (or its arguments) is outside the supported subset."""


# --- AST -----------------------------------------------------------------

_TEXT: Final = "text"
_ARGUMENT: Final = "argument"
_PLURAL: Final = "plural"
_SELECT: Final = "select"

#: Sentinel for a quoted ``'#'``: renders as a literal ``#`` even inside
#: a plural, where a bare ``#`` means the number. Restored at the end of
#: :func:`format_message`; patterns never contain it (private-use code).
_QUOTED_HASH: Final = "\ue000"


@dataclass(frozen=True)
class _Text:
    value: str


@dataclass(frozen=True)
class _Argument:
    name: str
    format_type: str | None = None
    style: str | None = None


@dataclass(frozen=True)
class _Plural:
    name: str
    ordinal: bool
    offset: float
    options: dict[str, tuple[_Node, ...]]


@dataclass(frozen=True)
class _Select:
    name: str
    options: dict[str, tuple[_Node, ...]]


_Node = _Text | _Argument | _Plural | _Select


class _Parser:
    """Recursive-descent parser for the supported pattern subset."""

    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.pos = 0
        self._depth = 0

    def parse(self) -> tuple[_Node, ...]:
        nodes = self._parse_message(top_level=True)
        if self.pos != len(self.pattern):
            raise MessageFormatError(f"unexpected trailing text at offset {self.pos}")
        return nodes

    def _parse_message(self, *, top_level: bool) -> tuple[_Node, ...]:
        self._depth += 1
        if self._depth > MAX_NESTING:
            raise MessageFormatError(f"message is nested deeper than {MAX_NESTING} levels")
        try:
            return self._parse_message_nodes(top_level=top_level)
        finally:
            self._depth -= 1

    def _parse_message_nodes(self, *, top_level: bool) -> tuple[_Node, ...]:
        nodes: list[_Node] = []
        text: list[str] = []

        def flush() -> None:
            if text:
                nodes.append(_Text("".join(text)))
                text.clear()

        while self.pos < len(self.pattern):
            char = self.pattern[self.pos]
            if char == "'":
                quoted = self._parse_quote()
                if quoted is None:
                    # A lone apostrophe starts literal text (ICU rule: a
                    # single apostrophe before a non-special char is kept).
                    text.append(char)
                    self.pos += 1
                else:
                    text.append(quoted)
            elif char == "{":
                flush()
                nodes.append(self._parse_argument())
            elif char == "}":
                if top_level:
                    raise MessageFormatError(f"unmatched '}}' at offset {self.pos}")
                flush()
                return tuple(nodes)
            elif char == "#":
                text.append(char)
                self.pos += 1
            else:
                text.append(char)
                self.pos += 1
        if not top_level:
            raise MessageFormatError("unterminated '{': missing '}'")
        flush()
        return tuple(nodes)

    def _parse_quote(self) -> str | None:
        """Parse ICU apostrophe quoting at the current position.

        ``''`` is a literal apostrophe; ``'{'``, ``'}'``, ``'#'`` and
        ``'|'`` quote the special char; an apostrophe before ordinary text
        starts literal text (the apostrophe itself is kept, ICU rule).
        Returns the literal text, or ``None`` when the apostrophe is not
        quoting anything (caller keeps it verbatim).
        """
        assert self.pattern[self.pos] == "'"
        if self.pattern.startswith("''", self.pos):
            self.pos += 2
            return "'"
        if self.pos + 1 >= len(self.pattern):
            return None
        following = self.pattern[self.pos + 1]
        if following in "{}#":
            self.pos += 2
            if self.pos < len(self.pattern) and self.pattern[self.pos] == "'":
                self.pos += 1
            if following == "#":
                return _QUOTED_HASH
            return following
        # An apostrophe before ordinary text is a literal apostrophe (ICU
        # DOUBLE_OPTIONAL): only apostrophes before a syntax character
        # quote. The caller keeps it verbatim and advances one char, so a
        # later apostrophe can still open a quoted run (``'}'``).
        return None

    def _parse_argument(self) -> _Node:
        assert self.pattern[self.pos] == "{"
        self.pos += 1
        self._skip_spaces()
        name = self._parse_name()
        self._skip_spaces()
        if self._peek() == "}":
            self.pos += 1
            return _Argument(name)
        if self._peek() != ",":
            raise MessageFormatError(f"expected ',' or '}}' at offset {self.pos}")
        self.pos += 1
        self._skip_spaces()
        format_type = self._parse_name()
        self._skip_spaces()
        if self._peek() == "}":
            self.pos += 1
            return self._make_typed(name, format_type, None)
        if self._peek() != ",":
            raise MessageFormatError(f"expected ',' or '}}' at offset {self.pos}")
        self.pos += 1
        self._skip_spaces()
        if format_type in ("plural", "selectordinal", "select"):
            node = self._parse_choices(name, format_type)
            self._skip_spaces()
            if self._peek() != "}":
                raise MessageFormatError(f"expected '}}' at offset {self.pos}")
            self.pos += 1
            return node
        # Simple type with a style (``{n, number, integer}``).
        start = self.pos
        depth = 0
        while self.pos < len(self.pattern):
            char = self.pattern[self.pos]
            if char == "{":
                depth += 1
            elif char == "}":
                if depth == 0:
                    break
                depth -= 1
            self.pos += 1
        style = self.pattern[start : self.pos].strip() or None
        if self.pos >= len(self.pattern):
            raise MessageFormatError("unterminated '{': missing '}'")
        self.pos += 1
        return self._make_typed(name, format_type, style)

    def _make_typed(self, name: str, format_type: str, style: str | None) -> _Node:
        if format_type in ("number", "date", "time"):
            return _Argument(name, format_type, style)
        raise MessageFormatError(f"unsupported format type {format_type!r}")

    def _parse_choices(self, name: str, format_type: str) -> _Node:
        offset = 0.0
        rest = self.pattern[self.pos :]
        if rest.startswith("offset:"):
            self.pos += len("offset:")
            self._skip_spaces()
            number = self._parse_number_literal()
            offset = float(number)
            self._skip_spaces()
        options: dict[str, tuple[_Node, ...]] = {}
        while True:
            self._skip_spaces()
            if self._peek() == "}":
                break
            selector = self._parse_selector()
            self._skip_spaces()
            if self._peek() != "{":
                raise MessageFormatError(f"expected '{{' at offset {self.pos}")
            self.pos += 1
            options[selector] = self._parse_message(top_level=False)
            if self.pos >= len(self.pattern) or self.pattern[self.pos] != "}":
                raise MessageFormatError("unterminated option: missing '}'")
            self.pos += 1
        if format_type == "select":
            if "other" not in options:
                raise MessageFormatError("select requires an 'other' option")
            return _Select(name, options)
        if "other" not in options:
            raise MessageFormatError(f"{format_type} requires an 'other' option")
        return _Plural(name, ordinal=format_type == "selectordinal", offset=offset, options=options)

    def _parse_selector(self) -> str:
        if self._peek() == "=":
            self.pos += 1
            return "=" + self._parse_number_literal()
        return self._parse_name()

    def _parse_number_literal(self) -> str:
        start = self.pos
        while self.pos < len(self.pattern) and (
            self.pattern[self.pos].isdigit() or self.pattern[self.pos] in ".-"
        ):
            self.pos += 1
        literal = self.pattern[start : self.pos]
        if not literal:
            raise MessageFormatError(f"expected a number at offset {self.pos}")
        return literal

    def _parse_name(self) -> str:
        start = self.pos
        while self.pos < len(self.pattern) and (
            self.pattern[self.pos].isalnum() or self.pattern[self.pos] in "_.$"
        ):
            self.pos += 1
        name = self.pattern[start : self.pos].strip()
        if not name:
            raise MessageFormatError(f"expected an argument name at offset {self.pos}")
        return name

    def _skip_spaces(self) -> None:
        while self.pos < len(self.pattern) and self.pattern[self.pos].isspace():
            self.pos += 1

    def _peek(self) -> str:
        return self.pattern[self.pos] if self.pos < len(self.pattern) else ""


def analyze_message_details(
    pattern: str,
) -> tuple[set[str], list[set[str]], dict[str, str]]:
    """Arguments, plural categories and argument kinds in one parse.

    Used by ``erp i18n check`` so catalog validation shares the exact parser
    the API renders with; raises :class:`MessageFormatError` on bad ICU.
    """
    nodes = _Parser(pattern).parse()
    arguments: set[str] = set()
    plurals: list[set[str]] = []
    kinds: dict[str, str] = {}

    def walk(items: tuple[_Node, ...]) -> None:
        for node in items:
            if isinstance(node, _Argument):
                arguments.add(node.name)
                kinds[node.name] = node.format_type or ""
            elif isinstance(node, _Plural):
                arguments.add(node.name)
                kinds[node.name] = "selectordinal" if node.ordinal else "plural"
                plurals.append(set(node.options))
                for children in node.options.values():
                    walk(children)
            elif isinstance(node, _Select):
                arguments.add(node.name)
                kinds[node.name] = "select"
                for children in node.options.values():
                    walk(children)

    walk(nodes)
    return arguments, plurals, kinds


def analyze_message(pattern: str) -> tuple[set[str], list[set[str]]]:
    """Argument names and plural/selectordinal categories in a pattern."""
    arguments, plurals, _kinds = analyze_message_details(pattern)
    return arguments, plurals


def _coerce_number(value: Any, *, name: str) -> float:
    if isinstance(value, bool):
        raise MessageFormatError(f"argument {name!r} must be a number, got a boolean")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            raise MessageFormatError(f"argument {name!r} must be a number") from None
    raise MessageFormatError(f"argument {name!r} must be a number")


class _Formatter:
    def __init__(self, locale: str, args: dict[str, Any]) -> None:
        self.locale = locale
        self.args = args
        self.plural_stack: list[float] = []

    def render(self, nodes: tuple[_Node, ...]) -> str:
        parts: list[str] = []
        for node in nodes:
            parts.append(self._render_node(node))
        return "".join(parts)

    def _render_node(self, node: _Node) -> str:
        if isinstance(node, _Text):
            if "#" in node.value and self.plural_stack:
                current = self.plural_stack[-1]
                formatted = _formats.format_number(current, locale=self.locale)
                return node.value.replace("#", formatted)
            return node.value
        if isinstance(node, _Argument):
            return self._render_argument(node)
        if isinstance(node, _Select):
            return self._render_select(node)
        if isinstance(node, _Plural):
            return self._render_plural(node)
        raise MessageFormatError(f"unknown message node {node!r}")

    def _lookup(self, name: str) -> Any:
        if name not in self.args:
            raise MessageFormatError(f"missing argument {name!r}")
        return self.args[name]

    def _render_argument(self, node: _Argument) -> str:
        value = self._lookup(node.name)
        if node.format_type is None:
            if isinstance(value, bool):
                return "true" if value else "false"
            return str(value)
        if node.format_type == "number":
            number = _coerce_number(value, name=node.name)
            if node.style == "integer":
                return _formats.format_integer(number, locale=self.locale)
            return _formats.format_number(number, locale=self.locale)
        if node.format_type == "date":
            return _formats.format_date(value, locale=self.locale, style=node.style or "medium")
        if node.format_type == "time":
            return _formats.format_time(value, locale=self.locale, style=node.style or "short")
        raise MessageFormatError(f"unsupported format type {node.format_type!r}")

    def _render_select(self, node: _Select) -> str:
        value = self._lookup(node.name)
        key = str(value) if not isinstance(value, bool) else str(value).lower()
        branch = node.options.get(key, node.options["other"])
        return self.render(branch)

    def _render_plural(self, node: _Plural) -> str:
        raw = self._lookup(node.name)
        number = _coerce_number(raw, name=node.name)
        shifted = number - node.offset
        explicit = f"={_format_explicit(number)}"
        branch = node.options.get(explicit)
        if branch is None:
            category = _formats.plural_category(shifted, locale=self.locale, ordinal=node.ordinal)
            branch = node.options.get(category, node.options["other"])
        self.plural_stack.append(shifted)
        try:
            return self.render(branch)
        finally:
            self.plural_stack.pop()


def _format_explicit(number: float) -> str:
    if number.is_integer():
        return str(int(number))
    return repr(number)


def format_message(pattern: str, locale: str, args: dict[str, Any] | None = None) -> str:
    """Format one ICU pattern for a locale (subset documented above)."""
    try:
        nodes = _Parser(pattern).parse()
        return _Formatter(locale, dict(args or {})).render(nodes).replace(_QUOTED_HASH, "#")
    except RecursionError as exc:  # the parser caps nesting; this is the last line of defence
        raise MessageFormatError("message is too complex to format") from exc
