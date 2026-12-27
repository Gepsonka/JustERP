"""No text input of the API lets a character through that the database can't store (#536).

The first half reads the OpenAPI document and puts a NUL character into every
text of every route, one at a time. A new route is covered without a new test.
None of these requests reaches a route, so they need no database and no token.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from erp_api.main import create_app
from erp_api.module_routers import iter_served_routes
from erp_api.text_input import refuse_unstorable_text
from fastapi import Depends, FastAPI, Request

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


async def test_a_body_nested_too_deep_is_left_to_the_route() -> None:
    app = FastAPI(dependencies=[Depends(refuse_unstorable_text)])

    @app.post("/length")
    async def _length(request: Request) -> int:
        return len(await request.body())

    body = "[" * 100_000 + '"\\u0000"' + "]" * 100_000
    assert (await ask(app, "POST", "/length", content=body)).json() == len(body)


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
