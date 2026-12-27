"""Lists refuse nonsense in filters, cursors and searches with a 400 (issues #500, #518).

Whatever the client sends, the answer is a page or a 400 for the field that is
wrong, never a 500. A random test sends nonsense to every operator on every
type of field; the cases below it are the ones that once answered 500.
"""

from __future__ import annotations

import base64
import json
import random
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.filters import SUPPORTED_OPERATORS
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import NODE, drop_node, ensure_node
from test_resource_coercion import (  # noqa: F401 fixtures
    ADMIN_DSN,
    ENTITY,
    _app_for,
    _close_engine_pool,
    _create_full,
    _request,
    seed,
)

pytestmark = pytest.mark.db

LIST = f"/api/v1/resource/{ENTITY}"

#: A field of every type, with a value that fits it: as a column, as a custom
#: field and through a link.
COLUMNS: dict[str, Any] = {
    "title": "Typed one",
    "status": "Open",
    "qty": 3,
    "big": 2**40,
    "amount": "12.50",
    "active": True,
    "due_date": "2026-03-01",
    "due_at": "2026-03-01T10:00:00+00:00",
    "due_time": "10:30:00",
    "friend": "01a1981b-b060-7850-ac6f-0d651f9011c4",
    "version": 1,
    "id": "01a1981b-b060-7850-ac6f-0d651f9011c4",
    "created_at": "2026-03-01T10:00:00+00:00",
}
CUSTOM = {
    "c_text": ("data", "x"),
    "c_int": ("int", 3),
    "c_decimal": ("decimal", "1.5"),
    "c_check": ("check", True),
    "c_date": ("date", "2026-03-01"),
    "c_datetime": ("datetime", "2026-03-01T10:00:00+00:00"),
    "c_time": ("time", "10:30:00"),
    "c_link": ("link", "01a1981b-b060-7850-ac6f-0d651f9011c4"),
}
FIELDS = {
    **COLUMNS,
    **{name: value for name, (_, value) in CUSTOM.items()},
    **{f"friend.{name}": COLUMNS[name] for name in ("title", "qty", "amount", "due_at")},
}

NONSENSE: list[Any] = [
    None, True, False, 0, -1, 2**31, 2**63 - 1, 2**63, -(2**63) - 1, 10**400, 1.5, 1e308, -0.0,
    "", " ", "x", "\x00", "a\x00b", "\ud800", "\udfff\ud800", "😀", "\\", "a\\", "\\\\", "\\\\\\",
    "%", "_%\\_", "'; DROP TABLE x; --", "$1", "9" * 30, "9" * 5000, "-" + "9" * 5000, "١٢", "1e5",
    "1e200000", "-1e-200000", "1e999999999", "NaN", "sNaN", "Infinity", "-inf", "1_000", "0x10",
    "0001-01-01", "9999-12-31", "10000-01-01", "2026-02-30", "infinity", "20260301", "2026-W01-1",
    "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00", "2026-03-01T10:00:00+23:59",
    "2026-03-01T24:00:00", "10:30:00+14:00", "24:00", "10:30:00.123456789", "true", "null",
    "00000000-0000-0000-0000-000000000000", "urn:uuid:01a1981b-b060-7850-ac6f-0d651f9011c4",
    [], {}, [None], [[]], {"a": 1}, ["\x00", 2**70], [2**63, "x"], [["a"], "b", 3],
]  # fmt: skip


@pytest_asyncio.fixture
async def app(seed: dict[str, Any]) -> AsyncIterator[FastAPI]:  # noqa: F811
    """The entity with two documents and a custom field of every type."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.executemany(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
            " VALUES ($1, $2, 't99', $3, $2, 'custom')",
            [(ENTITY, name, fieldtype) for name, (fieldtype, _) in CUSTOM.items()],
        )
        await admin.execute(
            "UPDATE meta.entity SET definition ="
            " jsonb_insert(definition, '{fields,0}', $2::jsonb) WHERE key = $1",
            ENTITY,
            json.dumps({"name": "c_link", "type": "link", "target": ENTITY, "storage": "custom"}),
        )
    finally:
        await admin.close()
    invalidate_all_cached()
    application = _app_for(seed["member"])
    settings = application.state.rate_limit_settings
    application.state.rate_limit_settings = settings.model_copy(
        update={"rate_limit_enabled": False}
    )
    custom = {name: value for name, (_, value) in CUSTOM.items() if name != "c_link"}
    one = await _create_full(application, title="one", big=2**40, **custom)
    await _create_full(application, title="two", big=2**40, friend=one["id"], **custom)
    yield application


async def _filtered(app: FastAPI, condition: Any) -> httpx.Response:
    return await _request(app, "GET", LIST, params={"filters": json.dumps(condition)})


def _refused(response: httpx.Response, field: str) -> None:
    assert response.status_code == 400, response.text
    assert [problem["field"] for problem in response.json()["errors"]] == [field], response.text


def _cursor(payload: Any) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return base64.urlsafe_b64encode(text.encode()).decode()


async def test_nonsense_in_every_operator_and_type(app: FastAPI) -> None:
    rng = random.Random(502)
    operators = (*SUPPORTED_OPERATORS, "nonsense", None, 7, ["="])
    accepted = 0
    for field, good in FIELDS.items():
        for op in operators:
            bad = rng.sample(NONSENSE, 3)
            for value in (bad[0], [good, bad[1]], [bad[2], good, good]):
                condition = {"field": field, "op": op, "value": value}
                response = await _filtered(app, condition)
                if response.status_code == 200:
                    accepted += 1
                else:
                    _refused(response, field)
    # Some of it means something, or this tested only the refusals.
    assert accepted > 25


async def test_the_values_that_fit_are_accepted(app: FastAPI) -> None:
    for field, good in FIELDS.items():
        for op, value in (("=", good), ("in", [good, good]), ("is_null", None)):
            response = await _filtered(app, {"field": field, "op": op, "value": value})
            assert response.status_code == 200, (field, op, response.text)


async def test_nonsense_in_every_cursor(app: FastAPI) -> None:
    rng = random.Random(500)
    accepted = 0
    for field in [name for name in FIELDS if not name.startswith("c_")]:
        for order_by in (field, f"-{field}"):
            order = {"order_by": order_by, "limit": 1}
            page = await _request(app, "GET", LIST, params=order)
            assert page.status_code == 200, (field, page.text)
            cursor = page.json()["next_cursor"]
            payload = json.loads(base64.urlsafe_b64decode(cursor))
            following = await _request(app, "GET", LIST, params={**order, "cursor": cursor})
            assert following.status_code == 200, (field, following.text)
            for value in rng.sample(NONSENSE, 12):
                key = rng.choice("vvvi")
                changed = _cursor({**payload, key: value})
                response = await _request(app, "GET", LIST, params={**order, "cursor": changed})
                if response.status_code == 200:
                    accepted += 1
                else:
                    _refused(response, "cursor")
    assert accepted > 20


@pytest.mark.parametrize(
    ("field", "op", "value"),
    [
        ("qty", "=", 2**63),
        ("qty", "in", [1, -(2**63) - 1]),
        ("big", ">", "9" * 5000),
        ("c_int", "between", [0, 10**30]),
        ("friend.qty", "=", 2**63),
        ("amount", "=", "1e200000"),
        ("amount", ">", "NaN"),
        ("title", "=", "a\x00b"),
        ("c_text", "in", ["a", "\x00"]),
        ("title", "like", "%\x00%"),
        ("title", "=", "\ud800"),
        ("title", "like", "\\"),
        ("title", "like", "50%\\\\\\"),
        ("friend.title", "like", "x\\"),
        ("due_at", "<", "0001-01-01T00:00:00+14:00"),
        ("c_datetime", "=", "9999-12-31T23:59:59-12:00"),
    ],
)
async def test_values_no_column_can_hold(app: FastAPI, field: str, op: str, value: Any) -> None:
    _refused(await _filtered(app, {"field": field, "op": op, "value": value}), field)


async def test_numbers_beyond_a_small_column_match_nothing(app: FastAPI) -> None:
    """``qty`` is a 32-bit column. A larger number is an answerable question."""
    for op, found in (("=", 0), ("<", 2), (">", 0)):
        response = await _filtered(app, {"field": "qty", "op": op, "value": 2**40})
        assert response.status_code == 200, response.text
        assert len(response.json()["items"]) == found
    order = {"order_by": "qty"}
    cursor = _cursor({"f": "qty", "d": "asc", "v": 2**40, "i": str(uuid4())})
    page = await _request(app, "GET", LIST, params={**order, "cursor": cursor})
    assert (page.status_code, page.json()["items"]) == (200, []), page.text


async def test_like_finds_a_backslash(app: FastAPI) -> None:
    await _create_full(app, title="C:\\")
    response = await _filtered(app, {"field": "title", "op": "like", "value": "%\\\\"})
    assert [item["title"] for item in response.json()["items"]] == ["C:\\"]


@pytest.mark.parametrize(
    ("order_by", "value"),
    [
        ("qty", 2**63),
        ("qty", "9" * 5000),
        ("title", "a\x00b"),
        ("title", "\ud800"),
        ("created_at", "0001-01-01T00:00:00+14:00"),
        ("created_at", "9999-12-31T23:59:59-12:00"),
        ("amount", "1e200000"),
        ("friend.qty", 2**63),
    ],
)
async def test_cursors_with_values_no_column_can_hold(
    app: FastAPI, order_by: str, value: Any
) -> None:
    cursor = _cursor({"f": order_by, "d": "asc", "v": value, "i": str(uuid4())})
    page = await _request(app, "GET", LIST, params={"order_by": order_by, "cursor": cursor})
    _refused(page, "cursor")


@pytest.mark.parametrize(
    "payload",
    ["[" * 15_000, "9" * 5000, '{"v": ' + "9" * 5000 + "}", "[]", "null", "7", '"text"', "{"],
)
async def test_unreadable_json(app: FastAPI, payload: str) -> None:
    """Nesting and numbers that Python's parser refuses in its own way."""
    document = (await _request(app, "GET", LIST)).json()["items"][0]
    for path in (LIST, f"{LIST}/{document['id']}/timeline", f"{LIST}/{document['id']}/comments"):
        page = await _request(app, "GET", path, params={"cursor": _cursor(payload)})
        _refused(page, "cursor")
    _refused(await _request(app, "GET", LIST, params={"filters": payload}), "filters")


async def test_a_refusal_can_quote_a_broken_character(app: FastAPI) -> None:
    for condition in (
        {"field": "\ud800", "op": "=", "value": "x"},
        {"field": "title", "op": "\ud800", "value": "x"},
        {"\ud800": "x"},
    ):
        page = await _filtered(app, condition)
        assert page.status_code == 400, page.text
    saved = await _request(
        app,
        "POST",
        LIST,
        content=json.dumps({"title": "x", "\ud800": 1}),
        headers={"Content-Type": "application/json"},
    )
    assert saved.status_code == 400, saved.text


async def test_cursors_of_the_history_of_a_document(app: FastAPI) -> None:
    document = (await _request(app, "GET", LIST)).json()["items"][0]
    at, row = "2026-03-01T10:00:00+00:00", str(uuid4())
    for name in ("timeline", "comments"):
        path = f"{LIST}/{document['id']}/{name}"
        for payload in (
            {"at": "0001-01-01T00:00:00+14:00", "id": row},
            {"at": at, "id": "\ud800"},
            {"at": 5, "id": row},
            {"id": row},
            {"at": at},
        ):
            page = await _request(app, "GET", path, params={"cursor": _cursor(payload)})
            _refused(page, "cursor")
        page = await _request(app, "GET", path, params={"cursor": _cursor({"at": at, "id": row})})
        assert page.status_code == 200, page.text


async def test_searches_for_a_nul_character(app: FastAPI) -> None:
    document = (await _request(app, "GET", LIST)).json()["items"][0]
    for path in (
        f"{LIST}/search",
        f"{LIST}/{document['id']}/mentionable",
        "/api/v1/access/users",
    ):
        _refused(await _request(app, "GET", path, params={"q": "a\x00b"}), "q")


async def test_a_tree_filter_with_a_name_no_document_can_have(
    seed: dict[str, Any],  # noqa: F811
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_node(admin)
    invalidate_all_cached()
    try:
        application = _app_for(seed["member"])
        for op in ("descendant_of", "ancestor_of"):
            for value in ("a\x00b", "\ud800"):
                condition = {"field": "parent", "op": op, "value": value}
                page = await _request(
                    application,
                    "GET",
                    f"/api/v1/resource/{NODE}",
                    params={"filters": json.dumps(condition)},
                )
                _refused(page, "parent")
    finally:
        await drop_node(admin)
        await admin.close()
        invalidate_all_cached()
