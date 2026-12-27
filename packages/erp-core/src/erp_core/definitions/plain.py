"""What a definition from outside must not contain, whatever its keys mean.

Definitions made in the app arrive as JSON from a browser or a script. This
check comes before the rules of the model, which would fail on such data in
their own ways: numbers that JSON does not have, texts that Postgres or a file
cannot hold, and data that is too large or too deep to work with.
"""

from __future__ import annotations

import math
import re
from typing import Final

__all__ = ["MAX_DEPTH", "MAX_TEXT", "MAX_VALUES", "implausible", "readable"]

#: Limits for one definition. The largest that ships has 6,000 characters.
MAX_TEXT: Final = 1_000_000
MAX_VALUES: Final = 50_000
MAX_DEPTH: Final = 32
_MAX_INT: Final = 2**63

#: NUL, which Postgres cannot store, and halves of a character, which no file can.
_UNSTORABLE: Final = re.compile("[\x00\ud800-\udfff]")

type _Path = tuple[str | int, ...]


def implausible(data: object) -> list[tuple[_Path, str]]:
    """What is wrong with ``data`` as ``(path, message)``.

    Stops at the first limit it meets, because data without an end has no
    further problems worth naming.
    """
    found: list[tuple[_Path, str]] = []
    waiting: list[tuple[_Path, object]] = [((), data)]
    values = text = 0
    while waiting:
        path, node = waiting.pop()
        values += 1
        text += _length(node)
        if values > MAX_VALUES:
            return [((), f"is too large: more than {MAX_VALUES} values")]
        if text > MAX_TEXT:
            return [((), f"is too large: more than {MAX_TEXT} characters")]
        if len(path) > MAX_DEPTH:
            return [(path[:2], f"is nested too deeply: more than {MAX_DEPTH} levels")]
        if problem := _problem(node):
            found.append((path, problem))
        elif isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and _UNSTORABLE.search(key):
                    found.append((path, f"has the key {readable(key)}, which cannot be stored"))
                waiting.append(((*path, key if isinstance(key, str) else readable(key)), value))
        elif isinstance(node, list):
            waiting += [((*path, index), value) for index, value in enumerate(node)]
    return found[::-1]


def _length(node: object) -> int:
    if isinstance(node, dict):
        return sum(len(key) for key in node if isinstance(key, str))
    return len(node) if isinstance(node, str) else 0


def _problem(node: object) -> str | None:
    if not isinstance(node, dict | list | str | int | float | None):
        return f"must be JSON, got a {type(node).__name__}"
    if isinstance(node, str) and _UNSTORABLE.search(node):
        return "holds a character that cannot be stored (NUL or half of a surrogate pair)"
    if isinstance(node, float) and not math.isfinite(node):
        return f"must be a number, got {node}"
    if isinstance(node, int) and not -_MAX_INT <= node < _MAX_INT:
        return "is too large a number"
    return None


def readable(value: object, limit: int = 80) -> str:
    """``value`` for a message: short, and nothing that a terminal or a log cannot print."""
    try:
        text = repr(value)
    except (RecursionError, ValueError):  # very deep, or a number with thousands of digits
        return f"a {type(value).__name__}"
    text = text.encode("utf-8", "backslashreplace").decode()
    return text if len(text) <= limit else f"{text[:limit]}..."
