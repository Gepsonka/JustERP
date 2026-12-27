"""Rows that name a line of another document: ``line_of`` in the metadata (issue #501).

Without any module: an order of the scratch ``t24`` entities copies lines of
another order. The modules' own tests cover the billing.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_api.sdk_backend import ApiEngineBackend
from erp_core import errors
from erp_core.db import engine_transaction_for_job
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import build_engine_registries
from erp_core.sdk import EngineHandle
from erp_core.testing import ID_SPELLINGS
from test_child_tables import (
    ADMIN_DSN,
    CHILD,
    PARENT,
    _app_for,
    _close_engine_pool,
    _request,
    order_seed,
)

__all__ = ["_close_engine_pool", "order_seed"]

pytestmark = pytest.mark.db

COPIED = [{"field": "lines[0].source_line", "code": "not_a_linked_line"}]


async def _describe(admin: asyncpg.Connection, entity: str, field: dict[str, Any]) -> None:
    """Add ``field`` to the entity, as a metadata sync would."""
    await admin.execute(
        "UPDATE meta.entity SET definition = jsonb_set(definition, '{fields}',"
        " (definition -> 'fields') || $2::jsonb) WHERE key = $1",
        entity,
        json.dumps([field]),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, $2, 't24', 'data', $2, 'column')",
        entity,
        field["name"],
    )


type Link = Callable[[str], Awaitable[None]]


@pytest_asyncio.fixture
async def link(order_seed: dict[str, Any]) -> AsyncIterator[Link]:
    """Let order lines name a line of the given entity; ``source`` names its document."""
    admin = await asyncpg.connect(ADMIN_DSN)

    async def _link(entity: str) -> None:
        await admin.execute("ALTER TABLE t24.shop_order ADD COLUMN source uuid")
        await admin.execute("ALTER TABLE t24.order_line ADD COLUMN source_line uuid")
        held = {"type": "data", "column": {"type": "uuid"}}
        await _describe(admin, PARENT, {"name": "source", **held})
        line_of = {"document": "source", "entity": entity}
        await _describe(admin, CHILD, {"name": "source_line", **held, "line_of": line_of})
        invalidate_all_cached()

    try:
        yield _link
    finally:
        await admin.close()


def _copy(line: str | None = None, **header: Any) -> dict[str, Any]:
    lines = [{"item_code": "W", "qty": 1, "source_line": line}]
    return {"title": "Copy", "lines": lines, **header}


async def _save(app: Any, values: dict[str, Any]) -> Any:
    return await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=values)


def _problems(response: Any) -> list[dict[str, str]]:
    assert response.status_code == 400, response.text
    return [
        {"field": problem["field"], "code": problem["code"]}
        for problem in response.json()["errors"]
    ]


@pytest.mark.parametrize("spell", ID_SPELLINGS.values(), ids=ID_SPELLINGS)
async def test_a_line_of_the_named_document(
    order_seed: dict[str, Any],
    link: Link,
    spell: Callable[[str], str],
) -> None:
    await link(CHILD)
    app = _app_for(order_seed["member"])
    first = (await _save(app, _copy())).json()
    second = (await _save(app, _copy())).json()
    line = first["lines"][0]["id"]

    saved = await _save(app, _copy(spell(line), source=spell(first["id"])))
    assert saved.status_code == 201, saved.text
    assert (saved.json()["source"], saved.json()["lines"][0]["source_line"]) == (first["id"], line)

    # Without a named document any line will do; one of another document will not.
    assert (await _save(app, _copy(spell(line)))).status_code == 201
    assert _problems(await _save(app, _copy(spell(line), source=second["id"]))) == COPIED
    assert _problems(await _save(app, _copy(str(uuid.uuid4())))) == COPIED


async def test_every_wrong_row_is_named(order_seed: dict[str, Any], link: Link) -> None:
    await link(CHILD)
    app = _app_for(order_seed["member"])
    line = (await _save(app, _copy())).json()["lines"][0]["id"]
    values = _copy()
    row = values["lines"][0]
    values["lines"] = [{**row, "source_line": name} for name in (str(uuid.uuid4()), line, None)]
    values["lines"].append({**row, "source_line": str(uuid.uuid4())})

    assert [problem["field"] for problem in _problems(await _save(app, values))] == [
        "lines[0].source_line",
        "lines[3].source_line",
    ]


async def test_the_check_without_a_write_names_a_wrong_row(
    order_seed: dict[str, Any], link: Link
) -> None:
    await link(CHILD)
    member = order_seed["member"]
    registries = await build_engine_registries()
    async with engine_transaction_for_job(tenant_id=member["tenant_id"]) as tx:
        engine = EngineHandle(
            tx, registries, member["tenant_id"], member["user_id"], ("Tenant Admin",)
        )
        with pytest.raises(errors.ValidationError) as raised:
            await ApiEngineBackend().validate_document(engine, PARENT, _copy(str(uuid.uuid4())))
    assert [problem["field"] for problem in raised.value.field_errors] == [COPIED[0]["field"]]


@pytest.mark.parametrize("deleted", ["line", "document", "marked line"])
async def test_a_deleted_line_is_no_line(
    order_seed: dict[str, Any], link: Link, deleted: str
) -> None:
    await link(CHILD)
    app = _app_for(order_seed["member"])
    first = (await _save(app, _copy())).json()
    line = first["lines"][0]["id"]
    path = f"/api/v1/resource/{PARENT}/{first['id']}"
    if deleted == "line":
        change = {"version": first["version"], "lines": []}
        gone = await _request(app, "PATCH", path, json=change)
        assert gone.status_code == 200, gone.text
    elif deleted == "document":
        gone = await _request(app, "DELETE", path, json={"version": first["version"]})
        assert gone.status_code == 204, gone.text
    else:
        admin = await asyncpg.connect(ADMIN_DSN)
        await admin.execute("UPDATE t24.order_line SET deleted_at = now() WHERE id = $1", line)
        await admin.close()

    assert _problems(await _save(app, _copy(line))) == COPIED
    assert _problems(await _save(app, _copy(line, source=first["id"]))) == COPIED


async def test_naming_another_document_checks_the_rows_that_stay(
    order_seed: dict[str, Any],
    link: Link,
) -> None:
    await link(CHILD)
    app = _app_for(order_seed["member"])
    first = (await _save(app, _copy())).json()
    second = (await _save(app, _copy())).json()
    copy = (await _save(app, _copy(first["lines"][0]["id"], source=first["id"]))).json()
    path = f"/api/v1/resource/{PARENT}/{copy['id']}"

    moved = {"version": copy["version"], "source": second["id"]}
    assert _problems(await _request(app, "PATCH", path, json=moved)) == COPIED

    # Naming the same document in capitals names no other one.
    same = {"version": copy["version"], "source": first["id"].upper(), "title": "Kept"}
    kept = await _request(app, "PATCH", path, json=same)
    assert kept.status_code == 200, kept.text
    assert kept.json()["source"] == first["id"]


async def test_lines_of_a_module_that_is_not_installed(
    order_seed: dict[str, Any],
    link: Link,
) -> None:
    await link("gone.Line")
    app = _app_for(order_seed["member"])

    assert _problems(await _save(app, _copy(str(uuid.uuid4())))) == COPIED
    assert (await _save(app, _copy())).status_code == 201


@pytest.mark.parametrize("place", ["header", "row"])
async def test_null_empties_an_id_and_a_blank_is_refused(
    order_seed: dict[str, Any], link: Link, place: str
) -> None:
    """The rule of every link (issue #449); what is not sent stays."""
    await link(CHILD)
    app = _app_for(order_seed["member"])
    first = (await _save(app, _copy())).json()
    line = first["lines"][0]["id"]
    copy = (await _save(app, _copy(line, source=first["id"]))).json()
    row = {"id": copy["lines"][0]["id"], "item_code": "W", "qty": 1}
    path = f"/api/v1/resource/{PARENT}/{copy['id']}"

    def _change(value: str | None) -> dict[str, Any]:
        change = (
            {"source": value} if place == "header" else {"lines": [{**row, "source_line": value}]}
        )
        return {**change, "version": copy["version"]}

    async def _held() -> tuple[str | None, str | None]:
        read = (await _request(app, "GET", path)).json()
        return read["source"], read["lines"][0]["source_line"]

    field = "source" if place == "header" else "lines[0].source_line"
    for blank in ("", "  "):
        refused = await _request(app, "PATCH", path, json=_change(blank))
        assert refused.status_code == 400, refused.text
        assert [problem["field"] for problem in refused.json()["errors"]] == [field]
        values = _copy(blank) if place == "row" else _copy(source=blank)
        created = await _save(app, values)
        assert created.status_code == 400, created.text
        assert [problem["field"] for problem in created.json()["errors"]] == [field]
    assert await _held() == (first["id"], line)

    emptied = await _request(app, "PATCH", path, json=_change(None))
    assert emptied.status_code == 200, emptied.text
    assert await _held() == ((None, line) if place == "header" else (first["id"], None))

    copy = emptied.json()
    unsent = {"title": "Other", "lines": [row], "version": copy["version"]}
    assert (await _request(app, "PATCH", path, json=unsent)).status_code == 200
    assert await _held() == ((None, line) if place == "header" else (first["id"], None))
