"""No text input of the API lets a character through that the database can't store (#536).

The first half reads the OpenAPI document and puts a NUL character into every
text of every route, one at a time. A new route is covered without a new test.
None of these requests reaches a route, so they need no database and no token.
"""

from __future__ import annotations

import itertools
import json
import re
import tracemalloc
from collections import Counter
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from erp_api import text_input
from erp_api.main import create_app
from erp_api.module_routers import iter_served_routes
from erp_api.text_input import refuse_unstorable_value
from erp_core.errors import ValidationError
from erp_core.filters import UNSTORABLE_TEXT
from fastapi import FastAPI, Request

NUL = "a\x00b"
#: A file whose name has a NUL. Written by hand: httpx would escape it.
UPLOAD = {
    "headers": {"Content-Type": "multipart/form-data; boundary=x"},
    "content": (
        f'--x\r\nContent-Disposition: form-data; name="file"; filename="{NUL}"\r\n'
        "Content-Type: text/csv\r\n\r\nname\r\n--x--\r\n"
    ).encode(),
}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
SOME_ID = "00000000-0000-0000-0000-000000000001"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(scope="module")
def app() -> FastAPI:
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("RATE_LIMIT_ENABLED", "false")
        return create_app()


async def ask(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def refused_field(answer: httpx.Response) -> str | None:
    """The field a 400 names, or ``None`` for any other answer."""
    if answer.status_code != 400:
        return None
    problem = answer.json()
    assert problem["type"] == "validation_error"
    [entry] = problem["errors"]
    assert entry["code"] == "unstorable_text"
    return str(entry["field"])


# ---------------------------------------------------------------------------
# Every text of the OpenAPI document
# ---------------------------------------------------------------------------
def operations(document: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method.upper() in METHODS:
                shared = item.get("parameters", [])
                parameters = [*shared, *operation.get("parameters", [])]
                yield method.upper(), path, {**operation, "parameters": parameters}


def filled(path: str, /, **values: str) -> str:
    """The path with an id for every parameter, except for the given ones."""
    return re.sub(r"{([^}:]+)[^}]*}", lambda m: quote(values.get(m[1], SOME_ID), safe=""), path)


def bodies(
    document: dict[str, Any], schema: dict[str, Any], seen: tuple[str, ...] = ()
) -> Iterator[Any]:
    """The smallest JSON values of the schema with a NUL in one of its texts each."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        if name not in seen:
            yield from bodies(document, document["components"]["schemas"][name], (*seen, name))
        return
    for part in (*schema.get("anyOf", ()), *schema.get("oneOf", ()), *schema.get("allOf", ())):
        yield from bodies(document, part, seen)
    match schema.get("type"):
        case "string":
            yield NUL
        case "array":
            items = schema.get("items") or {"type": "string"}
            yield from ([item] for item in bodies(document, items, seen))
        case "object":
            yield from _objects(document, schema, seen)


def _objects(
    document: dict[str, Any], schema: dict[str, Any], seen: tuple[str, ...]
) -> Iterator[Any]:
    for name, part in schema.get("properties", {}).items():
        yield from ({name: value} for value in bodies(document, part, seen))
    if schema.get("additionalProperties", "properties" not in schema):
        yield {"some_field": NUL}
        yield {NUL: "text"}


def requests(
    document: dict[str, Any],
) -> Iterator[tuple[str, str, str, str | None, dict[str, Any]]]:
    """``(where, method, path, field, what to send)`` for every text there is."""
    for method, path, operation in operations(document):
        for parameter in operation["parameters"]:
            where, name = parameter["in"], parameter["name"]
            if where == "path":
                yield where, method, filled(path, **{name: NUL}), name, {}
            elif where == "query":
                yield where, method, filled(path), name, {"params": {name: NUL}}
            else:
                yield where, method, filled(path), name.lower(), {"headers": {name: NUL}}
        for kind, content in (operation.get("requestBody") or {}).get("content", {}).items():
            if kind == "multipart/form-data":
                yield "form", method, filled(path), "file", UPLOAD
            else:
                for body in bodies(document, content["schema"]):
                    yield "body", method, filled(path), None, {"json": body}


async def test_every_text_of_every_documented_route(app: FastAPI) -> None:
    let_through: list[str] = []
    tried: Counter[str] = Counter()
    for where, method, path, field, sent in requests(app.openapi()):
        tried[where] += 1
        found = refused_field(await ask(app, method, path, **sent))
        if found is None or found != (field or found):
            let_through.append(f"{method} {path} ({where} {field}): {found}")
    assert let_through == []
    # A document that can no longer be read this way must not pass for empty.
    assert tried["path"] > 100
    assert tried["query"] > 50
    assert tried["header"] >= 4
    assert tried["body"] > 150
    assert tried["form"] >= 3


async def test_the_routes_outside_the_document_as_well(app: FastAPI) -> None:
    """Such as those of the modules under ``/api/v1/m`` and the generic ones."""
    let_through = []
    routes = [
        (method, path)
        for path, methods in iter_served_routes(app.routes)
        for method in methods & METHODS
        if path != "/openapi.json"  # Starlette's own, which reads no input
    ]
    assert len(routes) > 300
    assert any(path.startswith("/api/v1/m/") for _, path in routes)
    for method, path in routes:
        answer = await ask(app, method, filled(path), params={"anything": NUL})
        if refused_field(answer) != "anything":
            let_through.append(f"{method} {path}: {answer.status_code}")
    assert let_through == []


# ---------------------------------------------------------------------------
# What counts, and which field is named
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def echo() -> FastAPI:
    app = create_app(module_routers=[])

    @app.post("/echo")
    async def _echo(request: Request) -> Any:
        return json.loads(await request.body())

    @app.post("/typed")
    async def _typed(value: dict[str, Any]) -> Any:
        return value

    return app


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"name": NUL}, "name"),
        ({"name": "\ud800"}, "name"),
        ({"name": "half \udc00 pair"}, "name"),
        ({"lines": [{"notes": "fine"}, {"notes": NUL}]}, "lines[1].notes"),
        ({"items": [{"lines": [{"notes": NUL}]}]}, "items[0].lines[0].notes"),
        ({"tags": ["fine", NUL]}, "tags"),
        ({"settings": {"deep": {"deeper": NUL}}}, "settings"),
        ({"settings": {NUL: 1}}, "settings"),
        ({NUL: 1}, "body"),
        ([NUL], "body"),
        (NUL, "body"),
        ({"x" * 300: NUL}, "body"),
    ],
)
@pytest.mark.parametrize("path", ["/echo", "/typed"])
async def test_the_field_is_named(echo: FastAPI, path: str, body: Any, field: str) -> None:
    answer = await ask(echo, "POST", path, content=json.dumps(body))
    assert refused_field(answer) == field


async def test_a_body_in_another_encoding_is_read_too(echo: FastAPI) -> None:
    body = json.dumps({"name": NUL}).encode("utf-16")
    assert refused_field(await ask(echo, "POST", "/echo", content=body)) == "name"
    fine = json.dumps({"name": "fine"}).encode("utf-16")
    assert (await ask(echo, "POST", "/echo", content=fine)).json() == {"name": "fine"}


@pytest.mark.parametrize("kind", ["multipart/form-data; boundary=x", "text/plain", "image/png"])
async def test_the_content_type_is_no_way_around_it(echo: FastAPI, kind: str) -> None:
    body = json.dumps({"name": NUL})
    answer = await ask(echo, "POST", "/echo", content=body, headers={"Content-Type": kind})
    assert refused_field(answer) == "name"


@pytest.mark.parametrize("text", ["Kovács 😀 \U0001f9fe", r"C:\u0000", "tab\tand\nline", ""])
@pytest.mark.parametrize("plain", [True, False])
async def test_every_other_text_passes(echo: FastAPI, text: str, plain: bool) -> None:
    body = json.dumps({"name": text}, ensure_ascii=not plain)
    answer = await ask(echo, "POST", "/echo", content=body.encode(), params={"q": text})
    assert answer.json() == {"name": text}


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        (rb"\ud83d\ude00", True),
        (rb"\uD83D\uDE00\ud83d\ude00", True),
        (rb"\\ud83d", True),
        (rb"\\\\u0000", True),
        ("\ud000 \ud7ff".encode(), True),
        (rb"\\\u0000", False),
        (rb"\ud83d", False),
        (rb"\ude00\ud83d", False),
        (rb"\ud83d\ud83d\ude00", False),
        (rb"\ud83d\ude00\ude00", False),
        (rb"\ud83d\\\\\ude00", False),
        (b"\xed\xa0\x80", False),
        (b"\xed\xbf\xbf", False),
        (rb"\ud83d" + b"\xed\xb8\x80", False),
    ],
)
async def test_the_bytes_tell_a_pair_from_half_of_one(
    echo: FastAPI, text: bytes, stored: bool
) -> None:
    answer = await ask(echo, "POST", "/echo", content=b'{"name": "' + text + b'"}')
    assert refused_field(answer) == (None if stored else "name")
    value = json.loads(b'"' + text + b'"')
    if stored:
        assert answer.json() == {"name": value}
        refuse_unstorable_value(value)
    else:
        with pytest.raises(ValidationError):
            refuse_unstorable_value(value)


def test_the_bytes_and_the_parsed_text_agree() -> None:
    """The search of the bytes against what Python's JSON reader makes of them."""
    parts = ["\\", "\\\\", "\\u", "0000", "\\u0000", "\\ud83d", "\\uDE00", "d83d", "a", "\\n"]
    parts += ["\ud83d", "\ude00", "\ud000", "é", "\x00"]
    agreed = Counter[bool]()
    for length in range(5):
        for chosen in itertools.product(parts, repeat=length):
            body = f'"{"".join(chosen)}"'.encode("utf-8", "surrogatepass")
            try:
                bad = UNSTORABLE_TEXT.search(json.loads(body)) is not None
            except ValueError:
                continue
            assert text_input._has_unstorable_text(body) == bad, body
            agreed[bad] += 1
    assert min(agreed.values()) > 4_000


# ---------------------------------------------------------------------------
# What a request without a token can cost
# ---------------------------------------------------------------------------
MEGABYTE = 1_000_000
COSTLY = {
    "whole pairs and many values": b'["\\ud83d\\ude00"' + b",[]" * (MEGABYTE // 3) + b"%s]",
    "millions of small values": b"[1" + b",1" * MEGABYTE + b"%s]",
    "deep nesting": b"[" * MEGABYTE + b"1%s" + b"]" * MEGABYTE,
    "escaped backslashes": b'["' + rb"\\" * (MEGABYTE // 2) + b'"%s]',
}


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The sizes of the bodies that the check parses."""
    sizes: list[int] = []

    def loads(body: bytes) -> Any:
        sizes.append(len(body))
        return json.loads(body)

    reader = SimpleNamespace(loads=loads, dumps=json.dumps, detect_encoding=json.detect_encoding)
    monkeypatch.setattr(text_input, "json", reader)
    return sizes


@pytest.fixture
def length() -> FastAPI:
    app = create_app(module_routers=[])

    @app.post("/length")
    async def _length(request: Request) -> int:
        return len(await request.body())

    return app


@pytest.mark.parametrize("body", COSTLY.values(), ids=COSTLY.keys())
async def test_a_large_body_is_never_parsed(
    length: FastAPI, parsed: list[int], body: bytes
) -> None:
    fine = body.replace(b"%s", b"")
    assert (await ask(length, "POST", "/length", content=fine)).json() == len(fine)
    # One real NUL doesn't open the way to more work.
    bad = body.replace(b"%s", rb',"\u0000"')
    assert refused_field(await ask(length, "POST", "/length", content=bad)) == "body"
    assert parsed == []


async def test_a_small_body_is_parsed_once_and_only_to_name_the_field(
    length: FastAPI, parsed: list[int]
) -> None:
    room = b" " * (64 * 1024 - len(rb'{"a":"\u0000"}'))
    fine = rb'{"a":"\ud83d\ude00"}'
    assert (await ask(length, "POST", "/length", content=fine)).json() == len(fine)
    assert parsed == []
    for spaces, field in ((room, "a"), (room + b" ", "body")):
        bad = rb'{"a":"\u0000"' + spaces + b"}"
        assert refused_field(await ask(length, "POST", "/length", content=bad)) == field
    assert parsed == [64 * 1024]


@pytest.mark.parametrize("small", [b"1,", b"[],", b"{},"])
async def test_a_small_body_of_many_values_is_not_parsed(
    length: FastAPI, parsed: list[int], small: bytes
) -> None:
    """21,800 small lists fit into 64 KB and took 27 ms to parse, without signing in."""

    def body(marks: int) -> bytes:
        per_value = 1 if small == b"1," else 2
        around = 3  # the object, the list, the comma after it
        values, rest = divmod(marks - around, per_value)
        return b'{"b":[' + small * values + b"1," * rest + rb'1],"a":"\u0000"}'

    many = body(43_000 if len(small) == 3 else 30_000)
    assert len(many) < 64 * 1024 + len(small) * 100
    for marks, field in ((1000, "a"), (1001, "body")):
        bad = body(marks)
        assert sum(map(bad.count, b",[{")) == marks
        assert refused_field(await ask(length, "POST", "/length", content=bad)) == field
    assert parsed == [len(body(1000))]
    assert refused_field(await ask(length, "POST", "/length", content=many[: 64 * 1024])) == "body"
    assert len(parsed) == 1


async def test_the_deepest_body_that_is_parsed_can_be(length: FastAPI, parsed: list[int]) -> None:
    deep = b"[" * 1000 + rb'"\u0000"' + b"]" * 1000
    assert refused_field(await ask(length, "POST", "/length", content=deep)) == "body"
    assert len(parsed) == 1


async def test_a_small_body_nested_too_deep_is_refused(length: FastAPI) -> None:
    bad = b"[" * 30_000 + rb'"\u0000"' + b"]" * 30_000
    assert refused_field(await ask(length, "POST", "/length", content=bad)) == "body"


async def test_a_long_name_is_not_copied_for_every_value(
    length: FastAPI, parsed: list[int]
) -> None:
    rows = b",".join([b"{}"] * 490)  # about as many as are parsed
    bad = b'{"' + b"x" * 30_000 + b'":[' + rows + rb',{"a":"\u0000"}]}'
    assert len(bad) < 64 * 1024
    tracemalloc.start()
    try:
        assert refused_field(await ask(length, "POST", "/length", content=bad)) == "body"
        assert tracemalloc.get_traced_memory()[1] < 5_000_000
    finally:
        tracemalloc.stop()
    assert parsed == [len(bad)]


async def test_the_message_is_in_the_language_of_the_reader(echo: FastAPI) -> None:
    texts = {
        language: (
            await ask(
                echo, "POST", "/echo", json={"name": NUL}, headers={"Accept-Language": language}
            )
        ).json()["errors"][0]["message"]
        for language in ("en", "hu")
    }
    assert "can't be stored" in texts["en"]
    assert "nem tárolható" in texts["hu"]
