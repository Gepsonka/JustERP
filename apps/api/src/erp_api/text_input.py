"""Text that the database can't store is refused before any route runs (issue #536).

Postgres stores neither a NUL character nor half of a surrogate pair, in no
``text`` and no ``jsonb`` column. Such a character has no use in a name or a
search, so this one dependency of the whole app answers 400 for the field,
whichever route it was sent to. Routes and modules need no check of their own.

Bytes that are not text, such as an uploaded file, are none of its business.
Text packed inside another text (the ``filters`` of a list, a page cursor) is
checked for the same characters where it is unpacked (:mod:`erp_core.filters`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from typing import Any, Final

from erp_core import errors
from erp_core.filters import UNSTORABLE_TEXT
from fastapi import Request
from starlette.datastructures import FormData

__all__ = ["checks_its_items", "refuse_unstorable_text", "refuse_unstorable_value"]

_CHECKS_ITS_ITEMS: Final = "__checks_its_items__"

#: What a JSON body with such a character contains: its escape, or a NUL byte (as
#: in UTF-16). Escapes of whole pairs match as well, so a hit is only a reason to look.
_SUSPECT: Final = re.compile(rb"\\u(?:0000|[dD][89a-fA-F])|\x00")


def checks_its_items[**P, R](endpoint: Callable[P, R]) -> Callable[P, R]:
    """For a route whose body has ``items`` that each get an answer of their own.

    One bad item must not keep the good ones out, so the route calls
    :func:`refuse_unstorable_value` for each of them. The rest of the request is
    checked as everywhere.
    """
    setattr(endpoint, _CHECKS_ITS_ITEMS, True)
    return endpoint


def refuse_unstorable_value(value: Any) -> None:
    """400 at the first field of a parsed JSON value that contains such a character."""
    _refuse_first(_value_texts(value))


async def refuse_unstorable_text(request: Request) -> None:
    """400 at the first text of the request that contains such a character."""
    _refuse_first(_texts_around_the_body(request))
    form = getattr(request, "_form", None)  # set when the route takes a form
    if isinstance(form, FormData):
        _refuse_first(_form_texts(form))
    elif request.method not in {"GET", "HEAD"}:
        own_items = hasattr(request.scope.get("endpoint"), _CHECKS_ITS_ITEMS)
        _refuse_first(_json_texts(await request.body(), without_items=own_items))


def _refuse_first(texts: Iterator[tuple[str, str]]) -> None:
    for name, value in texts:
        if UNSTORABLE_TEXT.search(value):
            raise _refused(name)


def _refused(name: str) -> errors.ValidationError:
    field = name if name and not UNSTORABLE_TEXT.search(name) else "body"
    message = "contains a character that can't be stored"
    return errors.ValidationError(
        f"Invalid request: {field} {message}",
        field_errors=[{"field": field, "code": "unstorable_text", "message": message}],
        code="unstorable_text",
        params={"field": field},
    )


def _texts_around_the_body(request: Request) -> Iterator[tuple[str, str]]:
    for name, value in request.path_params.items():
        yield name, str(value)
    for name, value in request.query_params.multi_items():
        yield "query", name
        yield name, value
    yield from request.headers.items()


def _form_texts(form: FormData) -> Iterator[tuple[str, str]]:
    for name, value in form.multi_items():
        yield "body", name
        yield name, value if isinstance(value, str) else value.filename or ""


def _json_texts(body: bytes, *, without_items: bool) -> Iterator[tuple[str, str]]:
    if _SUSPECT.search(body) is None:
        return
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        return  # Not JSON: what the route makes of it is up to the route.
    if without_items and isinstance(document, dict):
        document.pop("items", None)
    yield from _value_texts(document)


def _value_texts(document: Any) -> Iterator[tuple[str, str]]:
    # A stack and no recursion: a body may be nested deeper than Python's limit.
    stack: list[tuple[str, Any, bool]] = [("", document, True)]
    while stack:
        name, value, inside = stack.pop()
        if isinstance(value, str):
            yield name, value
        elif isinstance(value, dict):
            for key, item in value.items():
                yield name, key
                # Inside a JSON value there are no fields: it is one itself.
                field = (f"{name}.{key}" if name else key) if inside else name
                stack.append((field, item, False))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                row = isinstance(item, dict)
                stack.append((f"{name}[{index}]" if row else name, item, row))
