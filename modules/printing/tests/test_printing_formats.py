"""What holds for every print format, whoever saves it (issue #454)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.child_process import ChildCaller
from erp_core.data import TenantConnection
from erp_core.db import get_pool
from erp_core.sdk import In, update, update_where
from erp_printing import formats
from erp_printing.fixtures import DefaultFormat, seed_formats
from erp_printing.formats import VERSIONED
from erp_printing.service import PRINT_FORMAT
from printing_helpers import API, CUSTOMER, Shop, waits_for_a_lock, work

pytestmark = pytest.mark.db

FORMAT = "/api/v1/resource/printing.PrintFormat"

#: Another value for everything that decides what a print looks like.
CHANGES: dict[str, Any] = {
    "title": "Changed",
    "template": "<p>changed</p>",
    "header_html": "<p>header</p>",
    "footer_html": "<p>footer</p>",
    "header_first_page_html": "<p>first header</p>",
    "footer_first_page_html": "<p>first footer</p>",
    "paper_size": "A5",
    "orientation": "landscape",
    "margin_top_mm": 21,
    "margin_bottom_mm": 22,
    "margin_left_mm": 23,
    "margin_right_mm": 24,
    "custom_width_mm": 100,
    "custom_height_mm": 200,
    "show_page_numbers": False,
    "show_watermark": False,
}
SHIPPED: DefaultFormat = {
    "key": "test.customer.standard",
    "entity_key": CUSTOMER,
    "title": "Shipped",
    "template": "<p>shipped</p>",
    "header_html": "",
    "footer_html": "",
}


async def _history(shop: Shop, format_id: str) -> list[dict[str, Any]]:
    versions: list[dict[str, Any]] = await shop.call(
        shop.admin, "GET", f"{API}/formats/{format_id}/versions", status=200
    )
    return versions


async def _edit(shop: Shop, format_id: str, *, status: int = 200, **values: Any) -> dict[str, Any]:
    edited: dict[str, Any] = await shop.call(
        shop.admin, "PATCH", f"{API}/formats/{format_id}", status=status, json=values
    )
    return edited


async def _edit_as_record(shop: Shop, format_id: str, **values: Any) -> None:
    """The way the generic form and the MCP tools save."""
    record = await shop.call(shop.admin, "GET", f"{FORMAT}/{format_id}", status=200)
    await shop.call(
        shop.admin,
        "PATCH",
        f"{FORMAT}/{format_id}",
        status=200,
        json={**values, "version": record["version"]},
    )


async def _restore(shop: Shop, format_id: str, version: int, *, status: int = 200) -> Any:
    return await shop.call(
        shop.admin,
        "POST",
        f"{API}/formats/{format_id}/restore",
        status=status,
        json={"version": version},
    )


def test_the_tests_change_everything_a_version_holds() -> None:
    assert set(CHANGES) == set(VERSIONED)


# -- versions --------------------------------------------------------------


@pytest.mark.parametrize("save", [_edit, _edit_as_record])
async def test_every_part_of_a_format_makes_a_version(shop: Shop, save: Any) -> None:
    """One at a time: also an edit of nothing but the first-page header or footer."""
    made = await shop.format()
    for number, (name, value) in enumerate(CHANGES.items(), start=2):
        await save(shop, made["id"], **{name: value})
        newest = (await _history(shop, made["id"]))[0]
        assert (name, newest["version"], newest[name]) == (name, number, value)


@pytest.mark.parametrize("save", [_edit, _edit_as_record])
async def test_what_does_not_change_the_print_makes_no_version(shop: Shop, save: Any) -> None:
    made = await shop.format()
    await save(shop, made["id"], is_default=True)
    await save(shop, made["id"], disabled=True)
    await save(shop, made["id"], title=made["title"], template=made["template"])
    assert [row["version"] for row in await _history(shop, made["id"])] == [1]


async def _defaults(shop: Shop) -> list[tuple[str, str]]:
    rows = await shop.db.fetch(
        "SELECT entity_key, title FROM printing.print_format"
        " WHERE tenant_id = $1 AND is_default AND deleted_at IS NULL"
        " AND title LIKE 'Mine%' ORDER BY entity_key, title",
        shop.tenant_id,
    )
    return [(row["entity_key"], row["title"]) for row in rows]


@pytest.mark.parametrize("save", [_edit, _edit_as_record])
async def test_a_new_default_takes_over_from_the_old_one(shop: Shop, save: Any) -> None:
    await shop.format("Mine: contact", entity="crm.Contact", is_default=True)
    first = await shop.format("Mine 1", is_default=True)
    second = await shop.format("Mine 2")
    await save(shop, second["id"], is_default=True)
    assert await _defaults(shop) == [("crm.Contact", "Mine: contact"), (CUSTOMER, "Mine 2")]
    # An edit of another format leaves the default alone.
    await save(shop, first["id"], title="Mine first")
    assert await _defaults(shop) == [("crm.Contact", "Mine: contact"), (CUSTOMER, "Mine 2")]


async def test_a_format_created_as_the_default_takes_over(shop: Shop) -> None:
    await shop.format("Mine 1", is_default=True)
    body = {"entity_key": CUSTOMER, "title": "Mine 2", "template": "<p>x</p>", "is_default": True}
    await shop.call(shop.admin, "POST", FORMAT, status=201, json=body)
    assert await _defaults(shop) == [(CUSTOMER, "Mine 2")]


async def _create(shop: Shop, title: str, *, record: bool, status: int) -> Any:
    entity = {"entity_key" if record else "entity": CUSTOMER}
    body = {**entity, "title": title, "template": "<p>x</p>", "is_default": True}
    path = FORMAT if record else f"{API}/formats"
    return await shop.call(shop.admin, "POST", path, status=status, json=body)


@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("with_old", [False, True])
@pytest.mark.parametrize("create", [False, True])
async def test_two_defaults_at_the_same_time(
    shop: Shop, record: bool, with_old: bool, create: bool
) -> None:
    """The second person is told; the format of the first stays the default."""
    if with_old:
        await shop.format("Mine: old", is_default=True)
    first, second = await shop.format("Mine 1"), await shop.format("Mine 2")

    async def _second() -> Any:
        if create:
            return await _create(shop, "Mine 3", record=record, status=409)
        path = f"{FORMAT if record else API + '/formats'}/{second['id']}"
        body: dict[str, Any] = {"is_default": True}
        if record:
            stored = await shop.call(shop.admin, "GET", path, status=200)
            body["version"] = stored["version"]
        return await shop.call(shop.admin, "PATCH", path, status=409, json=body)

    async with shop.db.transaction():
        await update(
            TenantConnection(shop.db, shop.tenant_id),
            PRINT_FORMAT,
            UUID(first["id"]),
            {"is_default": True},
        )
        refused = asyncio.create_task(_second())
        assert await waits_for_a_lock(refused)
    problem = await refused
    assert "Somebody else" in problem["detail"]
    assert await _defaults(shop) == [(CUSTOMER, "Mine 1")]


async def test_one_statement_cannot_make_two_defaults(shop: Shop) -> None:
    await shop.format("Mine: old", is_default=True)
    first, second = await shop.format("Mine 1"), await shop.format("Mine 2")
    with pytest.raises(asyncpg.UniqueViolationError):
        await update_where(
            TenantConnection(shop.db, shop.tenant_id),
            PRINT_FORMAT,
            {"is_default": True},
            {"id": In([UUID(first["id"]), UUID(second["id"])])},
        )
    assert await _defaults(shop) == [(CUSTOMER, "Mine: old")]


async def test_a_custom_size_can_be_chosen_when_the_format_has_one(shop: Shop) -> None:
    sized = await shop.format("Sized", custom_width_mm=100, custom_height_mm=200)
    assert (await _edit(shop, sized["id"], paper_size="Custom"))["paper_size"] == "Custom"
    unsized = await shop.format("Unsized")
    await _edit(shop, unsized["id"], status=400, paper_size="Custom")


async def test_a_format_created_as_a_record_has_its_first_version(shop: Shop) -> None:
    body = {"entity_key": CUSTOMER, "title": "By form", "template": "<p>{{ doc.name }}</p>"}
    made = await shop.call(shop.admin, "POST", FORMAT, status=201, json=body)
    history = await _history(shop, made["id"])
    assert [(row["version"], row["template"]) for row in history] == [(1, body["template"])]
    customer = await shop.customer()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    await work(shop.tenant_id, job["job_id"])
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"


@pytest.mark.parametrize(
    "wrong",
    [
        {"template": "{% if %}"},
        {"footer_first_page_html": "{{ 1 | no_such_filter }}"},
        {"entity_key": "crm.Nothing"},
        {"paper_size": "Custom"},
    ],
)
async def test_the_record_api_refuses_what_the_editor_refuses(
    shop: Shop, wrong: dict[str, Any]
) -> None:
    body = {"entity_key": CUSTOMER, "title": "Wrong", "template": "<p>ok</p>", **wrong}
    await shop.call(shop.admin, "POST", FORMAT, status=400, json=body)


async def test_a_format_stays_with_its_entity(shop: Shop) -> None:
    made = await shop.format()
    record = await shop.call(shop.admin, "GET", f"{FORMAT}/{made['id']}", status=200)
    await shop.call(
        shop.admin,
        "PATCH",
        f"{FORMAT}/{made['id']}",
        status=400,
        json={"entity_key": "crm.Contact", "version": record["version"]},
    )


# -- restore ---------------------------------------------------------------


async def test_restore_brings_back_everything_a_version_holds(shop: Shop) -> None:
    made = await shop.format()
    before = (await _history(shop, made["id"]))[0]
    await _edit(shop, made["id"], **CHANGES)
    assert await _restore(shop, made["id"], 1)
    newest = (await _history(shop, made["id"]))[0]
    current = await shop.call(shop.admin, "GET", f"{API}/formats/{made['id']}", status=200)
    assert newest["version"] == current["template_version"] == 3
    for name in VERSIONED:
        assert newest[name] == before[name] == current[name], name


async def test_restoring_what_is_already_there_makes_no_version(shop: Shop) -> None:
    made = await shop.format()
    await _restore(shop, made["id"], 1)
    assert [row["version"] for row in await _history(shop, made["id"])] == [1]


async def test_restoring_to_a_title_another_format_took_is_a_conflict(shop: Shop) -> None:
    made = await shop.format("Letter")
    await _edit(shop, made["id"], title="Letter, old")
    await shop.format("Letter")
    answer = await _restore(shop, made["id"], 1, status=409)
    assert "'Letter'" in answer["detail"]
    assert (await _history(shop, made["id"]))[0]["title"] == "Letter, old"


# -- titles ----------------------------------------------------------------


async def test_a_title_is_free_again_after_deleting(shop: Shop) -> None:
    made = await shop.format("Letter")
    await shop.call(shop.admin, "DELETE", f"{API}/formats/{made['id']}", status=204)
    again = await shop.format("Letter")
    assert again["id"] != made["id"]


async def test_two_entities_can_use_the_same_title(shop: Shop) -> None:
    await shop.format("Letter")
    await shop.format("Letter", entity="crm.Contact", template="<p>{{ doc.name }}</p>")
    answer = await shop.call(
        shop.admin,
        "POST",
        f"{API}/formats",
        status=409,
        json={"entity": CUSTOMER, "title": "Letter", "template": "<p>x</p>"},
    )
    assert "Letter" in answer["detail"]


# -- the check of the templates --------------------------------------------


async def _connections_during_the_check(
    monkeypatch: pytest.MonkeyPatch, saving: Callable[[], Awaitable[Any]]
) -> tuple[list[int], list[float]]:
    """How many connections are in use while the templates compile, and how long it may wait."""
    pool = await get_pool()
    used: list[int] = []
    waits: list[float] = []

    async def checked(*_templates: str, caller: ChildCaller) -> None:
        used.append(pool.get_size() - pool.get_idle_size())
        waits.append(caller.wait_seconds)

    with monkeypatch.context() as during:
        during.setattr(formats, "validate_templates_async", checked)
        await saving()
    return used, waits


async def test_a_format_is_checked_before_the_connection_that_saves_it(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A few saves at once would otherwise take every connection of the API (issue #522)."""
    made = await shop.format("Mine")
    for saving in (
        lambda: shop.format("New"),
        lambda: _edit(shop, made["id"], template="<p>changed</p>"),
        lambda: _restore(shop, made["id"], 1),
    ):
        used, waits = await _connections_during_the_check(monkeypatch, saving)
        assert (used, waits) == ([0], [3.0])
    assert (await _edit(shop, made["id"], title="Only the title"))["title"] == "Only the title"


async def test_a_format_saved_as_a_record_hardly_waits_with_its_connection(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, waits = await _connections_during_the_check(
        monkeypatch, lambda: _create(shop, "Record", record=True, status=201)
    )
    assert (used, waits) == ([1], [0.3])


async def test_a_refused_format_is_not_saved(shop: Shop) -> None:
    made = await shop.format("Mine")
    path = f"{API}/formats/{made['id']}"
    body = {"template": "{% if %}", "title": "Broken"}
    await shop.call(shop.admin, "PATCH", path, status=400, json=body)
    assert (await shop.call(shop.admin, "GET", path, status=200))["title"] == "Mine"


# -- shipped formats -------------------------------------------------------


async def _update_module(shop: Shop, *formats: DefaultFormat) -> list[str]:
    return await seed_formats(shop.db, tenant_id=shop.tenant_id, formats=formats)


async def _shipped(shop: Shop) -> dict[str, dict[str, Any]]:
    rows = await shop.db.fetch(
        "SELECT * FROM printing.print_format WHERE tenant_id = $1 AND is_system", shop.tenant_id
    )
    return {row["shipped_key"]: {**dict(row), "id": str(row["id"])} for row in rows}


async def test_a_renamed_shipped_format_survives_module_updates(shop: Shop) -> None:
    assert await _update_module(shop, SHIPPED) == ["Shipped"]
    shipped = (await _shipped(shop))[SHIPPED["key"]]
    await _edit(shop, shipped["id"], title="Our letter", template="<p>ours</p>")
    assert await _update_module(shop, SHIPPED) == []
    # A new title in the module does not make a second one either.
    assert await _update_module(shop, {**SHIPPED, "title": "Shipped, new name"}) == []
    after = (await _shipped(shop))[SHIPPED["key"]]
    assert (after["title"], after["template"]) == ("Our letter", "<p>ours</p>")


async def test_a_new_shipped_format_does_not_take_over(shop: Shop) -> None:
    """Its title is taken and the entity has a default: both stay the tenant's."""
    mine = await shop.format("Shipped", is_default=True)
    second = {**SHIPPED, "key": "test.customer.second"}
    assert await _update_module(shop, SHIPPED, second) == ["Shipped (2)", "Shipped (3)"]
    assert [row["is_default"] for row in (await _shipped(shop)).values()] == [False, False]
    current = await shop.call(shop.admin, "GET", f"{API}/formats/{mine['id']}", status=200)
    assert current["is_default"] is True


async def test_the_first_format_of_an_entity_is_its_default(shop: Shop) -> None:
    await _update_module(shop, SHIPPED, {**SHIPPED, "key": "test.second", "title": "Second"})
    shipped = await _shipped(shop)
    assert shipped[SHIPPED["key"]]["is_default"] is True
    assert shipped["test.second"]["is_default"] is False
    assert [row["version"] for row in await _history(shop, shipped["test.second"]["id"])] == [1]


async def test_a_shipped_format_cannot_be_deleted_by_any_route(shop: Shop) -> None:
    await _update_module(shop, SHIPPED)
    format_id = (await _shipped(shop))[SHIPPED["key"]]["id"]
    await shop.call(shop.admin, "DELETE", f"{API}/formats/{format_id}", status=409)
    await shop.call(shop.admin, "DELETE", f"{FORMAT}/{format_id}", status=409, json={"version": 1})


# -- a print uses the version it recorded ----------------------------------


async def test_a_print_uses_the_version_it_was_asked_with(shop: Shop) -> None:
    made = await shop.format(template="<p>first {{ doc.customer_name }}</p>")
    customer = await shop.customer("Acme")
    job = await shop.print(shop.admin, made["id"], customer["id"])
    batch = await shop.render_batch(shop.admin, [customer["id"]])
    await _edit(shop, made["id"], template="<p>second {{ doc.customer_name }}</p>")
    await work(shop.tenant_id, job["job_id"])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    for query, print_id in (
        ("SELECT pdf_key FROM printing.print_job WHERE id = $1::text::uuid", job["job_id"]),
        (
            "SELECT result_key FROM printing.print_batch WHERE id = $1::text::uuid",
            batch["batch_id"],
        ),
    ):
        printed = await shop.printed(await shop.db.fetchval(query, print_id))
        assert b"first Acme" in printed
        assert b"second" not in printed


async def test_a_print_survives_deleting_its_format(shop: Shop) -> None:
    made = await shop.format()
    customer = await shop.customer()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    await shop.call(shop.admin, "DELETE", f"{API}/formats/{made['id']}", status=204)
    await work(shop.tenant_id, job["job_id"])
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"
