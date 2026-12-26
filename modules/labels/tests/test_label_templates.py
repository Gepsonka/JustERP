"""Managing templates and stock: shipped ones, own ones, the editor's preview."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from erp_labels.model import parse_definition
from erp_labels.shipped import shipped_templates
from erp_labels.store import COMMON_STOCK, seed_stock
from labels_helpers import API, Shop, call

pytestmark = pytest.mark.db

RESOURCE = "/api/v1/resource/labels"
ITEM = f"{API}/templates/inventory.item"
NAME = {"id": "name", "type": "field", "value": "doc.item_name", "width": 30, "height": 5}


def body(*elements: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "title": "Own",
        "entity": "inventory.Item",
        "definition": {"elements": list(elements)},
        **more,
    }


async def save_item(shop: Shop, version: int | None = None, **element: Any) -> dict[str, Any]:
    """Change the first element of the shipped item label."""
    detail = await call(shop.boss, "GET", ITEM, status=200)
    detail["definition"]["elements"][0].update(element)
    saved: dict[str, Any] = await call(
        shop.boss,
        "PUT",
        ITEM,
        status=200,
        json={
            "title": "ignored",
            "entity": "inventory.Item",
            "definition": detail["definition"],
            "version": version,
        },
    )
    return saved


async def test_shipped_templates_are_there_without_setup(shop: Shop) -> None:
    found = await call(shop.worker, "GET", f"{API}/templates", status=200)
    assert {(t["key"], t["shipped"], t["changed"]) for t in found} == {
        ("inventory.item", True, False),
        ("inventory.stock_entry", True, False),
    }
    only = await call(
        shop.worker,
        "GET",
        f"{API}/templates",
        status=200,
        params={"entity": "inventory.StockEntry"},
    )
    assert [(t["key"], t["per_row"]) for t in only] == [("inventory.stock_entry", True)]


async def test_templates_of_a_disabled_module_are_gone(shop: Shop) -> None:
    await call(shop.boss, "POST", f"{API}/templates", status=201, json=body(NAME))
    await shop.admin_connection.execute(
        "UPDATE meta.tenant_module SET state = 'disabled'"
        " WHERE tenant_id = $1 AND module = 'inventory'",
        shop.tenant_id,
    )
    assert await call(shop.boss, "GET", f"{API}/templates", status=200) == []
    await call(shop.worker, "POST", f"{API}/jobs", status=404, json=shop.request())


async def test_change_of_a_shipped_template_is_stored_as_a_difference(shop: Shop) -> None:
    saved = await save_item(shop, font_size=14)
    assert (saved["changed"], saved["definition"]["elements"][0]["font_size"]) == (True, 14)
    row = await call(shop.boss, "GET", f"{RESOURCE}.LabelTemplate/{saved['row_id']}", status=200)
    assert json.loads(row["content"]) == {"elements": {"item_name": {"font_size": 14}}}
    assert row["base_key"] == "inventory.item"
    again = await save_item(shop, version=saved["version"], bold=False)
    assert again["definition"]["elements"][0]["font_size"] == 14
    assert again["definition"]["elements"][0]["bold"] is False


async def test_deleting_the_changes_brings_the_shipped_template_back(shop: Shop) -> None:
    saved = await save_item(shop, font_size=14)
    await call(
        shop.boss,
        "DELETE",
        f"{RESOURCE}.LabelTemplate/{saved['row_id']}",
        json={"version": saved["version"]},
    )
    fresh = await call(shop.boss, "GET", ITEM, status=200)
    assert (fresh["changed"], fresh["definition"]["elements"][0]["font_size"]) == (False, 12)
    # And it can be changed again.
    assert (await save_item(shop, font_size=15))["changed"] is True


async def test_module_update_reaches_a_changed_template(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_item(shop, font_size=14)
    shipped = shipped_templates()["inventory.item"]
    raw = shipped.definition.model_dump()
    raw["elements"][0]["height"] = 9
    monkeypatch.setattr(shipped, "elements", parse_definition(raw).elements)
    merged = await call(shop.boss, "GET", ITEM, status=200)
    first = merged["definition"]["elements"][0]
    assert (first["font_size"], first["height"]) == (14, 9)


async def test_changes_that_no_longer_fit_leave_the_shipped_template(shop: Shop) -> None:
    """After a module update the tenant still prints, and learns what is wrong."""
    saved = await save_item(shop, font_size=14)
    await shop.admin_connection.execute(
        "UPDATE labels.label_template SET content ="
        " jsonb_set(content, '{elements,item_name,font_size}', '\"big\"') WHERE id = $1",
        uuid.UUID(saved["row_id"]),
    )
    found = await call(shop.worker, "GET", f"{API}/templates", status=200)
    problems = {template["key"]: template["problem"] for template in found}
    assert "font_size" in problems["inventory.item"]
    assert problems["inventory.stock_entry"] is None
    detail = await call(shop.boss, "GET", ITEM, status=200)
    assert detail["definition"]["elements"][0]["font_size"] == 12
    await call(shop.worker, "POST", f"{API}/preview", status=200, json=shop.request())


async def test_outdated_save_is_refused(shop: Shop) -> None:
    saved = await save_item(shop, font_size=14)
    await save_item(shop, version=saved["version"], font_size=15)
    detail = await call(shop.boss, "GET", ITEM, status=200)
    late = {
        "title": "x",
        "entity": "inventory.Item",
        "definition": detail["definition"],
        "version": saved["version"],
    }
    await call(shop.boss, "PUT", ITEM, status=409, json=late)


async def test_two_first_changes_at_once_keep_one(shop: Shop) -> None:
    detail = await call(shop.boss, "GET", ITEM, status=200)
    change = {
        "title": "x",
        "entity": "inventory.Item",
        "definition": detail["definition"],
    }
    results = await asyncio.gather(*(call(shop.boss, "PUT", ITEM, json=change) for _ in range(2)))
    assert sum("key" in result for result in results) >= 1
    rows = "SELECT count(*) FROM labels.label_template WHERE tenant_id = $1"
    assert await shop.admin_connection.fetchval(rows, shop.tenant_id) == 1


async def test_own_template_can_be_made_changed_and_deleted(shop: Shop) -> None:
    made = await call(shop.boss, "POST", f"{API}/templates", status=201, json=body(NAME))
    path = f"{API}/templates/{made['key']}"
    change = body({**NAME, "x": 4}, title="Renamed", version=made["version"])
    saved = await call(shop.boss, "PUT", path, status=200, json=change)
    assert (saved["title"], saved["definition"]["elements"][0]["x"]) == ("Renamed", 4)
    await call(
        shop.boss,
        "DELETE",
        f"{RESOURCE}.LabelTemplate/{made['row_id']}",
        json={"version": saved["version"]},
    )
    await call(shop.boss, "GET", path, status=404)


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("doc.nothing", "no field 'nothing'"),
        ("doc.item_code.name", "'item_code' is not a link"),
        ("item_code", "starts with doc."),
        ("doc", "name a field"),
        ("user", "user.id instead of user"),
    ],
)
async def test_unknown_field_is_refused_when_saving(shop: Shop, value: str, problem: str) -> None:
    refused = await call(
        shop.boss, "POST", f"{API}/templates", status=400, json=body({**NAME, "value": value})
    )
    assert problem in refused["detail"]


async def test_template_for_lines_needs_the_document_as_entity(shop: Shop) -> None:
    line = {**NAME, "value": "doc.qty"}
    wrong = body(line, entity="inventory.StockEntryLine")
    refused = await call(shop.boss, "POST", f"{API}/templates", status=400, json=wrong)
    assert "document the rows belong to" in refused["detail"]
    no_rows = body(line, entity="inventory.StockEntry")
    no_rows["definition"]["rows"] = "remarks"
    refused = await call(shop.boss, "POST", f"{API}/templates", status=400, json=no_rows)
    assert "no rows called" in refused["detail"]


async def test_field_without_a_text_is_refused_when_saving(shop: Shop) -> None:
    wrong = body({**NAME, "value": "doc.lines"}, entity="inventory.StockEntry")
    refused = await call(shop.boss, "POST", f"{API}/templates", status=400, json=wrong)
    assert "'lines' cannot be printed" in refused["detail"]


async def test_changes_belong_to_the_document_of_their_template(shop: Shop) -> None:
    values = {
        "title": "Raw",
        "entity_key": "inventory.StockEntry",
        "base_key": "inventory.item",
        "content": {},
    }
    path = f"{RESOURCE}.LabelTemplate"
    refused = await call(shop.boss, "POST", path, status=400, json=values)
    assert "inventory.item is a label for inventory.Item" in refused["detail"]


async def test_generic_write_path_checks_the_content_too(shop: Shop) -> None:
    row = {"title": "Raw", "entity_key": "inventory.Item"}
    path = f"{RESOURCE}.LabelTemplate"
    for content, base in (
        ({"elements": [{**NAME, "value": "doc.nothing"}]}, None),
        ({"elements": []}, None),
        ({"elements": {"item_name": {"value": "doc.nothing"}}}, "inventory.item"),
        ({}, "inventory.unknown"),
    ):
        values = {**row, "content": content, **({"base_key": base} if base else {})}
        await call(shop.boss, "POST", path, status=400, json=values)


async def test_only_managers_change_templates_and_stock(shop: Shop) -> None:
    detail = await call(shop.worker, "GET", ITEM, status=200)
    change = {"title": "x", "entity": "inventory.Item", "definition": detail["definition"]}
    await call(shop.worker, "PUT", ITEM, status=403, json=change)
    await call(shop.worker, "POST", f"{API}/templates", status=403, json=body(NAME))
    await call(shop.worker, "GET", f"{API}/fields", status=403, params={"entity": "inventory.Item"})
    size = {"title": "New", "kind": "roll", "width_mm": "40", "height_mm": "20"}
    await call(shop.worker, "POST", f"{RESOURCE}.LabelStock", status=403, json=size)
    await call(shop.boss, "POST", f"{RESOURCE}.LabelStock", status=201, json=size)


# -- Editor ---------------------------------------------------------------------


async def test_fields_offer_links_and_the_document_of_a_line(shop: Shop) -> None:
    await shop.hide_field("inventory.Item", "description")
    found = await call(
        shop.boss,
        "GET",
        f"{API}/fields",
        status=200,
        params={"entity": "inventory.StockEntry", "rows": "lines"},
    )
    paths = [field["path"] for field in found["fields"]]
    assert [table["path"] for table in found["tables"]] == ["lines"]
    assert {"doc.qty", "doc.item.item_name", "doc.parent.posting_date"} <= set(paths)
    assert "doc.item.description" not in paths
    # Everything offered can be saved.
    elements = [{**NAME, "id": f"f{i}", "value": path} for i, path in enumerate(paths[:60])]
    template = body(*elements, entity="inventory.StockEntry")
    template["definition"]["rows"] = "lines"
    await call(shop.boss, "POST", f"{API}/templates", status=201, json=template)


async def editor_preview(shop: Shop, entity: str, *elements: dict[str, Any]) -> dict[str, Any]:
    request = {
        "entity": entity,
        "definition": {"elements": list(elements)},
        "stock_id": shop.stocks["roll-50x30"],
    }
    shown: dict[str, Any] = await call(
        shop.boss, "POST", f"{API}/templates/preview", status=200, json=request
    )
    return shown


async def test_editor_preview_uses_a_real_document_or_a_sample(shop: Shop) -> None:
    real = await editor_preview(shop, "inventory.Item", NAME)
    assert (real["sample"], real["width_mm"], real["height_mm"]) == (False, 50, 30)
    empty = await editor_preview(shop, "labels.LabelStock", {**NAME, "value": "doc.title"})
    assert empty["sample"] is False
    await shop.admin_connection.execute(
        "DELETE FROM inventory.stock_entry_line WHERE tenant_id = $1", shop.tenant_id
    )
    await shop.admin_connection.execute(
        "DELETE FROM inventory.item WHERE tenant_id = $1", shop.tenant_id
    )
    assert (await editor_preview(shop, "inventory.Item", NAME))["sample"] is True


async def test_editor_preview_shows_no_hidden_field(shop: Shop) -> None:
    code = {**NAME, "id": "code", "value": "doc.item_code"}
    shown = await editor_preview(shop, "inventory.Item", code)
    await shop.hide_field("inventory.Item", "item_code")
    hidden = await editor_preview(shop, "inventory.Item", code)
    assert hidden["image"] != shown["image"]
    assert hidden["hidden"] == ["inventory.Item.item_code"]


async def test_editor_preview_needs_the_right_to_edit(shop: Shop) -> None:
    request = {
        "entity": "inventory.Item",
        "definition": {"elements": [NAME]},
        "stock_id": shop.stocks["roll-50x30"],
    }
    await call(shop.worker, "POST", f"{API}/templates/preview", status=403, json=request)


# -- Stock ----------------------------------------------------------------------


async def test_impossible_stock_is_refused_on_create_and_change(shop: Shop) -> None:
    path = f"{RESOURCE}.LabelStock"
    sheet = {
        "title": "Too wide",
        "kind": "sheet",
        "width_mm": "70",
        "height_mm": "30",
        "columns": 4,
        "pitch_x_mm": "70",
    }
    refused = await call(shop.boss, "POST", path, status=400, json=sheet)
    assert "210 mm wide" in refused["detail"]
    a4 = f"{path}/{shop.stocks['a4-21']}"
    current = await call(shop.boss, "GET", a4, status=200)
    change = {"columns": 4, "version": current["version"]}
    await call(shop.boss, "PATCH", a4, status=400, json=change)


async def test_stock_problem_is_told_at_its_field_in_the_readers_language(shop: Shop) -> None:
    path = f"{RESOURCE}.LabelStock/{shop.stocks['a4-65']}"
    current = await call(shop.boss, "GET", path, status=200)
    hungarian = {"Accept-Language": "hu"}
    change = {"columns": 6, "page_size": "Letter", "version": current["version"]}
    refused = await call(shop.boss, "PATCH", path, status=400, json=change, headers=hungarian)
    text = "A címkékhez 245,85 mm kell, de az ív csak 215,9 mm széles."
    assert refused["detail"] == text
    assert [(e["field"], e["message"]) for e in refused["errors"]] == [("columns", text)]
    change = {"width_mm": "301", "height_mm": "2", "version": current["version"]}
    refused = await call(shop.boss, "PATCH", path, status=400, json=change, headers=hungarian)
    assert [(e["field"], e["message"]) for e in refused["errors"]] == [
        ("width_mm", "Legfeljebb 300."),
        ("height_mm", "Legalább 5."),
    ]


async def test_deleted_size_does_not_come_back_with_the_next_install(shop: Shop) -> None:
    assert len(shop.stocks) == len(COMMON_STOCK)
    small = await call(
        shop.boss, "GET", f"{RESOURCE}.LabelStock/{shop.stocks['a4-65']}", status=200
    )
    assert (small["width_mm"], small["pitch_x_mm"]) == ("38.1", "40.6")
    path = f"{RESOURCE}.LabelStock/{shop.stocks['roll-58x40']}"
    current = await call(shop.boss, "GET", path, status=200)
    await call(shop.boss, "DELETE", path, json={"version": current["version"]})
    await call(shop.boss, "GET", path, status=404)
    async with shop.admin_connection.transaction():
        assert await seed_stock(shop.admin_connection, tenant_id=shop.tenant_id) is False
