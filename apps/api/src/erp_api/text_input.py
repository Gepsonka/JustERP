"""Text that the database can't store is refused before any route runs (issue #536).

Postgres stores neither a NUL character nor half of a surrogate pair, in no
``text`` and no ``jsonb`` column. Such a character has no use in a name or a
search, so this one dependency of the whole app answers 400 for the field,
whichever route it was sent to. Routes and modules need no check of their own.

The check runs before sign-in and before the rate limit, so anybody can make it
work: it decides by searching the bytes, whose cost grows with their number and
nothing else. Only a small body of few values is parsed as well, to name the
field.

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

#: The escape of a NUL character or of half a pair, once escaped backslashes are gone:
#: a high half without a low one after it, or a low half without a high one before it.
_BAD_ESCAPE: Final = re.compile(
    rb"\\u(?:0000|[dD](?:"
    rb"[89abAB]..(?!\\u[dD][c-fC-F])"
    rb"|[c-fC-F](?<!\\u[dD][89abAB]..\\u[dD][c-fC-F])))",
    re.DOTALL,
)

#: Half a pair as raw bytes. That is no valid UTF-8, but Python's JSON reader takes it.
#: A raw NUL is not listed, since no JSON reader takes one inside a text.
_BAD_BYTES: Final = re.compile(rb"\xed[\xa0-\xbf]")

#: Up to this size a refused body is parsed to find the field.
_NAMED_UP_TO: Final = 64 * 1024

#: And up to this many ``,``, ``[`` and ``{``, of which every further value needs one:
#: 64 KB of small lists take five times as long to parse (issue #397).
_NAMED_UP_TO_MARKS: Final = 1000

#: A longer name is no help to anybody, and the caller chooses it.
_LONGEST_FIELD: Final = 200

#: Where a text is: the parts of its name from the last to the first.
type _Place = tuple[_Place, str] | None


def checks_its_items[**P, R](endpoint: Callable[P, R]) -> Callable[P, R]:
    """For a route whose body has ``items`` that each get an answer of their own.

    One bad item must not keep the good ones out, so the route reads the body itself
    and calls :func:`refuse_unstorable_value` for each item and for what is beside
    them. The rest of the request is checked as everywhere.
    """
    setattr(endpoint, _CHECKS_ITS_ITEMS, True)
    return endpoint


def refuse_unstorable_value(value: Any) -> None:
    """400 at the first field of a parsed JSON value that contains such a character."""
    # As it is: two halves that only stand side by side would be escaped like a pair.
    _refuse_json(json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass"))


async def refuse_unstorable_text(request: Request) -> None:
    """400 at the first text of the request that contains such a character."""
    _refuse_first(_texts_around_the_body(request))
    form = getattr(request, "_form", None)  # set when the route takes a form
    if isinstance(form, FormData):
        _refuse_first(_form_texts(form))
    elif request.method not in {"GET", "HEAD"} and not hasattr(
        request.scope.get("endpoint"), _CHECKS_ITS_ITEMS
    ):
        _refuse_json(await request.body())


def _refuse_first(texts: Iterator[tuple[str, str]]) -> None:
    for name, value in texts:
        if UNSTORABLE_TEXT.search(value):
            raise _refused(name)


def _refused(name: str) -> errors.ValidationError:
    usable = 0 < len(name) <= _LONGEST_FIELD and not UNSTORABLE_TEXT.search(name)
    field = name if usable else "body"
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


def _refuse_json(body: bytes) -> None:
    """400 if a JSON body has such a character; what is not JSON is up to the route."""
    text = _as_utf8(body)
    if text is None or not _has_unstorable_text(text):
        return
    if len(text) > _NAMED_UP_TO or sum(map(text.count, b",[{")) > _NAMED_UP_TO_MARKS:
        raise _refused("body")
    try:
        document = json.loads(text)
    except ValueError:
        return
    _refuse_first(_value_texts(document))


def _as_utf8(body: bytes) -> bytes | None:
    """The body as Python's JSON reader takes it, or ``None`` if that can't read it."""
    encoding = json.detect_encoding(body)
    try:
        text = body.decode(encoding, "surrogatepass")
    except UnicodeDecodeError:
        return None
    return body if encoding == "utf-8" else text.encode("utf-8", "surrogatepass")


def _has_unstorable_text(body: bytes) -> bool:
    # Not joined to nothing: the characters around a backslash could become an escape.
    escapes = body.replace(rb"\\", b"__")
    return bool(_BAD_ESCAPE.search(escapes) or _BAD_BYTES.search(body))


def _value_texts(document: Any) -> Iterator[tuple[str, str]]:
    # A stack and no recursion: a body may be nested deeper than Python's limit.
    # Names are put together for a text only: many values below one long name
    # would otherwise each carry a copy of it.
    stack: list[tuple[_Place, Any, bool]] = [(None, document, True)]
    while stack:
        place, value, inside = stack.pop()
        if isinstance(value, str):
            if UNSTORABLE_TEXT.search(value):
                yield _name(place), value
        elif isinstance(value, dict):
            for key, item in value.items():
                if UNSTORABLE_TEXT.search(key):
                    yield _name(place), key
                # Inside a JSON value there are no fields: it is one itself.
                part = f".{key}" if place else key
                stack.append(((place, part) if inside else place, item, False))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                row = isinstance(item, dict)
                stack.append(((place, f"[{index}]") if row else place, item, row))


def _name(place: _Place) -> str:
    parts = []
    while place:
        place, part = place
        parts.append(part)
    return "".join(reversed(parts))
