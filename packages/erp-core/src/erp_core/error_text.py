"""The text of an exception, without the row values of a database error (issue #403).

``str()`` of a Postgres error carries its detail, which can hold a whole row
("Failing row contains (…)", "Key (email)=(…) already exists"). A data error
quotes the rejected value in the message itself. Neither belongs in a log, a
dead letter or any other stored or shown error text, so use these functions
instead of ``str(exc)`` there:

- :func:`error_message` for ``str(exc)``;
- :func:`error_text` for ``Type: message``;
- :func:`error_traceback` for the formatted traceback.

They also clean the text of an exception that repeats a database error it was
raised from (``raise RuntimeError(f"import failed: {exc}") from exc``). They
cannot recognise a value that reached the text any other way.
"""

from __future__ import annotations

import re
import traceback
from collections.abc import Iterator
from typing import Final

import asyncpg

__all__ = ["LEFT_OUT", "error_message", "error_text", "error_traceback", "has_row_values"]

#: Stands where a row value was.
LEFT_OUT: Final = "[left out]"

#: SQLSTATE classes whose message itself quotes values: data exceptions
#: (asyncpg raises its own for a bad argument) and errors raised by SQL code.
_QUOTING_CLASSES: Final = ("22", "P0")


def error_message(exc: BaseException) -> str:
    """``str(exc)`` without row values, fit for a Postgres ``text`` column."""
    return _storable(_without_values(str(exc), exc))


def error_text(exc: BaseException) -> str:
    """``Type: message`` of ``exc`` without row values."""
    return f"{type(exc).__name__}: {error_message(exc)}"


def error_traceback(exc: BaseException) -> str:
    """The traceback of ``exc`` and its causes without row values."""
    lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    return _without_values("".join(lines), exc).rstrip("\n")


def has_row_values(exc: BaseException) -> bool:
    """Whether the text of ``exc`` or of an exception behind it can hold row values."""
    return any(True for _ in _values(exc))


def _values(exc: BaseException) -> Iterator[str]:
    """The parts of the exceptions behind ``exc`` that can hold row values."""
    for error in _chain(exc):
        if not isinstance(error, asyncpg.PostgresError):
            continue
        if error.detail:
            yield error.detail
        if (error.sqlstate or "").startswith(_QUOTING_CLASSES):
            yield from (part for part in (str(error.args[0]), error.hint) if part)
            # The conversion error behind a rejected argument quotes it too.
            if error.__cause__ is not None:
                yield from filter(None, map(str, _chain(error.__cause__)))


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
    # Longest first: one part may contain another.
    for part in sorted(set(_values(exc)), key=len, reverse=True):
        # A traceback indents every line of an exception group ("  | ").
        lines = (re.escape(line) for line in part.splitlines(keepends=True))
        text = re.sub(r"[ |]*".join(lines), LEFT_OUT, text)
    return text


def _storable(text: str) -> str:
    """``text`` without what a Postgres ``text`` value cannot hold."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode()
