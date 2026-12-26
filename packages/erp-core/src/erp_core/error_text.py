"""The text of an exception, without the row values of a database error (issue #403).

``str()`` of a Postgres error carries its detail, which can hold a whole row
("Failing row contains (…)", "Key (email)=(…) already exists"). A data error
quotes the rejected value in the message itself. Neither belongs in a log, a
dead letter or any other stored or shown error text, so use these functions
instead of ``str(exc)`` there:

- :func:`error_message` for ``str(exc)``;
- :func:`error_text` for ``Type: message``, with the SQLSTATE of a database error;
- :func:`error_traceback` for the formatted traceback.

What tells the cause stays: the constraint and column, a data error's text up
to the value (the type or the argument's number), and the traceback.

They also clean the text of an exception that repeats a database error it is
linked to (``raise … from exc``, or raised while handling it), whole, cut at
the end or as its ``repr``. They cannot recognise a value that reached the text
any other way: cut at the start, changed, taken out of the error on its own, in
a ``repr`` of a ``repr``, or in an exception raised later without a link. Nor do
they know the values in errors that are not Postgres's.
"""

from __future__ import annotations

import re
import traceback
from collections.abc import Iterator
from typing import Final, NamedTuple

import asyncpg

__all__ = ["LEFT_OUT", "error_message", "error_text", "error_traceback", "has_row_values"]

#: Stands where a row value was.
LEFT_OUT: Final = "[left out]"

#: SQLSTATE class of data exceptions, whose message quotes the value. asyncpg
#: raises its own for an argument it cannot encode.
_DATA_EXCEPTION: Final = "22"
#: Errors raised by SQL code, with a text of its own.
_RAISED: Final = "P0"
_SYNTAX_ERROR: Final = "42601"
#: Server files that parse values and not SQL, but call it a syntax error.
_VALUE_PARSERS: Final = ("tsquery", "tsvector", "jsonpath")

#: Where a value may start in a message, whatever quotes the server's language uses.
_VALUE_START: Final = re.compile(
    "[\"'`\\u00ab\\u00bb\\u2018-\\u201f\\u2039\\u203a\\u300c-\\u300f]|[:\\uff1a]\\s*"
)

#: Stands for :data:`LEFT_OUT` while a text is searched; no value looks like it.
_MARK: Final = "\ue000"

#: So much of a text is kept when it has values to leave out. The search goes
#: character by character on the event loop.
_SEARCHED: Final = 50_000

#: So many characters of a text identify it when its end was cut off.
_RECOGNISED: Final = 8


def error_message(exc: BaseException) -> str:
    """``str(exc)`` without row values, fit for a Postgres ``text`` column."""
    return _storable(_without_values(str(exc), exc))


def error_text(exc: BaseException) -> str:
    """``Type: message`` of ``exc`` without row values."""
    state = f" ({exc.sqlstate})" if isinstance(exc, asyncpg.PostgresError) and exc.sqlstate else ""
    return f"{type(exc).__name__}{state}: {error_message(exc)}"


def error_traceback(exc: BaseException) -> str:
    """The traceback of ``exc`` and its causes without row values."""
    lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    return _without_values("".join(lines), exc).rstrip("\n")


def has_row_values(exc: BaseException) -> bool:
    """Whether the text of ``exc`` or of an exception behind it can hold row values."""
    return any(True for _ in _unsafe_texts(exc))


class _Unsafe(NamedTuple):
    """A text with row values after its first ``safe`` characters."""

    text: str
    safe: int = 0


def _unsafe_texts(exc: BaseException) -> Iterator[_Unsafe]:
    """The texts behind ``exc`` that can hold row values."""
    for error in _chain(exc):
        if not isinstance(error, asyncpg.PostgresError):
            continue
        message = str(error.args[0]) if error.args else ""
        safe = _safe_length(error, message)
        if error.detail:
            # As str() has it: a cut detail is recognised by the message before it.
            before = f"{message}\nDETAIL:  "
            yield _Unsafe(before + error.detail, len(before) if safe == len(message) else safe)
            yield _Unsafe(error.detail)
        if safe < len(message):
            yield _Unsafe(message, safe)
        if error.hint and _quotes_values(error):
            yield _Unsafe(error.hint)
        # The conversion error behind a rejected argument quotes it too.
        if _quotes_values(error) and error.__cause__ is not None:
            for cause in map(str, _chain(error.__cause__)):
                if (start := _value_start(cause)) < len(cause):
                    yield _Unsafe(cause, start)


def _safe_length(error: asyncpg.PostgresError, message: str) -> int:
    """How much of ``message`` holds no value."""
    if _is_raised(error):
        return 0
    return _value_start(message) if _quotes_values(error) else len(message)


def _is_raised(error: asyncpg.PostgresError) -> bool:
    """Whether SQL code raised it: any text, under any SQLSTATE."""
    raised_by = getattr(error, "server_source_function", None)
    return raised_by == "exec_stmt_raise" or (error.sqlstate or "").startswith(_RAISED)


def _quotes_values(error: asyncpg.PostgresError) -> bool:
    state = error.sqlstate or ""
    if state == _SYNTAX_ERROR:
        return (getattr(error, "server_source_filename", None) or "").startswith(_VALUE_PARSERS)
    return state.startswith(_DATA_EXCEPTION) or _is_raised(error)


def _value_start(message: str) -> int:
    start = _VALUE_START.search(message)
    if start is None:
        return len(message)
    # "type uuid: " stays whole, a quote belongs to the value.
    return start.end() if start.group()[0] in ":\uff1a" else start.start()


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and every exception reachable from it, each once."""
    seen: set[int] = set()
    waiting: list[BaseException | None] = [exc]
    while waiting:
        error = waiting.pop()
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        yield error
        waiting += [error.__cause__, error.__context__]
        if isinstance(error, BaseExceptionGroup):
            waiting += error.exceptions


def _without_values(text: str, exc: BaseException) -> str:
    # Longest first: one text may contain another.
    unsafe = sorted(set(_unsafe_texts(exc)), key=lambda part: len(part.text), reverse=True)
    if not unsafe:
        return text
    # Whole copies at once: a value can be megabytes long.
    for part in unsafe:
        text = text.replace(part.text, part.text[: part.safe] + _MARK)
    text = text[:_SEARCHED]
    for part in unsafe:
        text = _leave_out(text, part)
    return text.replace(_MARK, LEFT_OUT)


#: One character, or a line break (group 1) with the indent that a traceback adds
#: to every line of an exception group ("  | ").
_UNIT: Final = re.compile("(\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029])[ |]*|[^\n]")


def _as_it_is(text: str) -> list[str]:
    return [
        re.escape(unit[1]) + "[ |]*" if unit[1] else re.escape(unit[0])
        for unit in _UNIT.finditer(text)
    ]


def _in_a_repr(text: str) -> list[str]:
    # Which quote is escaped depends on the text around it.
    return [rf"\\?{char}" if char in "'\"" else re.escape(repr(char)[1:-1]) for char in text]


def _leave_out(text: str, unsafe: _Unsafe) -> str:
    """Replace the values of ``unsafe`` in ``text``, where they may be cut short."""
    safe, values = unsafe.text[: unsafe.safe], unsafe.text[unsafe.safe :][:_SEARCHED]
    forms = [(units(safe), units(values)) for units in (_as_it_is, _in_a_repr)]
    heads = ["".join([*before, *after][:_RECOGNISED]) for before, after in forms]
    head = re.compile("|".join(heads))
    kept: list[str] = []
    position = 0
    while start := head.search(text, position):
        # A repr looks like the text itself up to the first character it escapes.
        value, end = max(
            (_matched(text, start.start(), *form) for form in forms), key=lambda span: span[1]
        )
        kept.append(text[position:value])
        if end > value:
            kept.append(_MARK)
        position = max(end, start.end())
        if end <= value:
            kept.append(text[value:position])
    return "".join([*kept, text[position:]])


def _matched(text: str, start: int, safe: list[str], values: list[str]) -> tuple[int, int]:
    """Where in ``text`` the values begin and end that follow ``safe`` at ``start``."""
    end = start
    value = None
    for index, unit in enumerate([*safe, *values]):
        if index == len(safe):
            value = end
        if (match := re.compile(unit).match(text, end)) is None:
            break
        end = match.end()
    return (end if value is None else value), end


def _storable(text: str) -> str:
    """``text`` without what a Postgres ``text`` value cannot hold."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode()
