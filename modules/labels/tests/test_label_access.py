"""Rights: nothing the caller may not read reaches a preview, a label or a file."""

from __future__ import annotations

import base64
import io
import uuid
from typing import Any

import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.storage import get_s3_client, s3_settings_from_env
from labels_helpers import API, Shop, add_member, call, pdf_text, print_file, run_job, scan
from PIL import Image

pytestmark = pytest.mark.db

ENTRY = {"entity": "inventory.StockEntry", "template": "inventory.stock_entry"}


def scanned(preview: dict[str, Any]) -> list[str]:
    image = Image.open(io.BytesIO(base64.b64decode(preview["image"])))
    return [text for _, text in scan(image)]


async def queued(shop: Shop, **request: Any) -> str:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request(**request))
    return str(job["id"])


async def test_hidden_field_is_empty_on_preview_and_label(shop: Shop) -> None:
    before = await print_file(shop, shop.worker)
    assert "Tűzőkapocs" in pdf_text(before)
    assert "CSAV-1" in pdf_text(before)
    await shop.hide_field("inventory.Item", "item_code")
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=shop.request())
    assert scanned(preview) == []
    assert preview["hidden"] == ["inventory.Item.item_code"]
    data = await print_file(shop, shop.worker)
    assert "Tűzőkapocs" in pdf_text(data)
    assert "CSAV-1" not in pdf_text(data)


async def test_hidden_field_of_a_linked_document(shop: Shop) -> None:
    await shop.hide_field("inventory.Item", "item_code")
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    request = shop.request(**ENTRY, rows=rows)
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert scanned(preview) == []
    assert "inventory.Item.item_code" in preview["hidden"]
    data = await print_file(shop, shop.worker, **ENTRY, rows=rows)
    assert "Tűzőkapocs" in pdf_text(data)
    assert "CSAV-1" not in pdf_text(data)


async def test_hidden_field_of_a_line(shop: Shop) -> None:
    await shop.hide_field("inventory.StockEntryLine", "qty")
    await shop.hide_field("inventory.StockEntryLine", "target_warehouse")
    body = {**ENTRY, "document_ids": [shop.entry]}
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    # The quantity is not given away through the number of copies either.
    assert [row["copies"] for row in found["rows"]] == [1, 1]
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    data = await print_file(shop, shop.worker, **ENTRY, rows=rows)
    assert "Átvevő" not in pdf_text(data)


async def test_linked_document_hidden_by_a_record_rule(shop: Shop) -> None:
    await shop.hide_rows(
        "inventory.Item", "Stock User", {"field": "item_code", "op": "=", "value": "ANYA-2"}
    )
    rows = [{"document_id": shop.entry, "row_id": line} for line in shop.lines]
    data = await print_file(shop, shop.worker, **ENTRY, rows=rows)
    assert "Tűzőkapocs" not in pdf_text(data)
    assert "CSAV-1" not in pdf_text(data)
    assert "Őszi" in pdf_text(data, 1)


async def test_entity_of_a_link_without_any_right(shop: Shop) -> None:
    await shop.set_rights("inventory.Warehouse", "Stock User")
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    data = await print_file(shop, shop.worker, **ENTRY, rows=rows)
    assert "Átvevő" not in pdf_text(data)
    assert "Tűzőkapocs" in pdf_text(data)


async def test_document_hidden_by_a_record_rule_does_not_exist(shop: Shop) -> None:
    await shop.hide_rows(
        "inventory.Item", "Stock User", {"field": "item_code", "op": "=", "value": "ANYA-2"}
    )
    for route in ("preview", "jobs"):
        await call(shop.worker, "POST", f"{API}/{route}", status=404, json=shop.request())
    body = {"entity": "inventory.Item", "template": "inventory.item"}
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    assert [row["document_id"] for row in found["rows"]] == [shop.items[1]]
    picked = {**body, "document_ids": [shop.items[0]]}
    await call(shop.worker, "POST", f"{API}/rows", status=404, json=picked)


async def test_lines_follow_their_document(shop: Shop) -> None:
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    picked = {**ENTRY, "document_ids": [shop.entry]}
    job = await queued(shop, **ENTRY, rows=rows)
    await run_job(shop.tenant_id, job)
    condition = {"field": "entry_type", "op": "=", "value": "Issue"}
    await shop.hide_rows("inventory.StockEntry", "Stock User", condition)
    for route in ("preview", "jobs"):
        request = shop.request(**ENTRY, rows=rows)
        await call(shop.worker, "POST", f"{API}/{route}", status=404, json=request)
    await call(shop.worker, "POST", f"{API}/rows", status=404, json=picked)
    listed = await call(shop.worker, "POST", f"{API}/rows", status=200, json=ENTRY)
    assert listed["rows"] == []
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=404)

    # A share opens this one document, and its lines with it.
    await shop.admin_connection.execute(
        "INSERT INTO core.doc_share"
        " (tenant_id, entity_key, document_id, shared_with_user_id)"
        " VALUES ($1, 'inventory.StockEntry', $2, $3)",
        shop.tenant_id,
        uuid.UUID(shop.entry),
        shop.worker["user_id"],
    )
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=picked)
    assert [row["row_id"] for row in found["rows"]] == shop.lines
    data = await print_file(shop, shop.worker, **ENTRY, rows=rows)
    assert "Tűzőkapocs" in pdf_text(data)
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=200)


async def test_hidden_table_hides_its_lines(shop: Shop) -> None:
    fields = {"entity": "inventory.StockEntry", "rows": "lines"}
    before = await call(shop.boss, "GET", f"{API}/fields", status=200, params=fields)
    assert "doc.qty" in [field["path"] for field in before["fields"]]
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    job = await queued(shop, **ENTRY, rows=rows)
    await run_job(shop.tenant_id, job)

    await shop.hide_field("inventory.StockEntry", "lines")
    for route in ("preview", "jobs"):
        request = shop.request(**ENTRY, rows=rows)
        await call(shop.worker, "POST", f"{API}/{route}", status=403, json=request)
    picked = {**ENTRY, "document_ids": [shop.entry]}
    await call(shop.worker, "POST", f"{API}/rows", status=403, json=picked)
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=404)
    template = await call(shop.boss, "GET", f"{API}/templates/inventory.stock_entry", status=200)
    editor = {
        "entity": "inventory.StockEntry",
        "definition": template["definition"],
        "stock_id": shop.stocks["roll-50x30"],
        "document_id": shop.entry,
    }
    await call(shop.boss, "POST", f"{API}/templates/preview", status=403, json=editor)
    after = await call(shop.boss, "GET", f"{API}/fields", status=200, params=fields)
    assert after["tables"] == []
    paths = [field["path"] for field in after["fields"]]
    assert paths
    assert all(path.startswith("doc.parent.") for path in paths)


async def test_user_roles_can_print_and_only_managers_edit(shop: Shop) -> None:
    """`All` stands for nobody by itself, so every role needs its own grant."""
    rights = await shop.admin_connection.fetch(
        "SELECT t.role, t.can_print, t.can_write FROM meta.permission AS t"
        " JOIN meta.permission AS s ON s.role = t.role AND s.entity_key = 'labels.LabelStock'"
        " WHERE t.entity_key = 'labels.LabelTemplate' AND t.can_read AND s.can_read"
    )
    users = {"Stock User", "Purchase Manager", "Purchase User", "Sales Manager", "Sales User"}
    managers = {"Tenant Admin", "Stock Manager"}
    assert {row["role"] for row in rights if row["can_print"]} == {*users, *managers, "All"}
    assert {row["role"] for row in rights if row["can_write"]} == managers


async def test_reading_is_not_enough_to_print(shop: Shop) -> None:
    await shop.set_rights("inventory.Item", "Stock User", "read")
    for route in ("preview", "jobs"):
        await call(shop.worker, "POST", f"{API}/{route}", status=403, json=shop.request())
    body = {
        "entity": "inventory.Item",
        "template": "inventory.item",
        "document_ids": [shop.items[0]],
    }
    await call(shop.worker, "POST", f"{API}/rows", status=403, json=body)


async def test_offer_follows_the_print_right_of_the_document(shop: Shop) -> None:
    await shop.set_rights("inventory.Item", "Stock User", "read")
    offered = await call(shop.worker, "GET", f"{API}/templates", status=200)
    assert {template["key"]: template["can_print"] for template in offered} == {
        "inventory.item": False,
        "inventory.stock_entry": True,
    }


async def test_editor_shows_no_document_its_author_may_not_print(shop: Shop) -> None:
    request = {
        "entity": "inventory.Item",
        "definition": {"elements": [{"id": "n", "type": "field", "value": "doc.name", "width": 9}]},
        "stock_id": shop.stocks["roll-50x30"],
    }
    path = f"{API}/templates/preview"
    assert (await call(shop.boss, "POST", path, status=200, json=request))["sample"] is False
    await shop.set_rights("inventory.Item", "Tenant Admin", "read")
    assert (await call(shop.boss, "POST", path, status=200, json=request))["sample"] is True


async def test_print_right_for_own_documents_only(shop: Shop) -> None:
    connection, role = shop.admin_connection, f"Packer {uuid.uuid4().hex}"
    grant = (
        "INSERT INTO meta.permission (entity_key, role, permlevel, module, if_owner, can_read,"
        " can_print) VALUES ($1, $2, 0, 'labels', $3, TRUE, $4)"
    )
    try:
        for entity, own, may_print in (
            ("inventory.Item", False, False),
            ("inventory.Item", True, True),
            ("labels.LabelTemplate", False, True),
            ("labels.LabelStock", False, False),
        ):
            await connection.execute(grant, entity, role, own, may_print)
        invalidate_all_cached()
        packer = await add_member(connection, shop.tenant_id, role)
        [offered] = await call(
            packer, "GET", f"{API}/templates", status=200, params={"entity": "inventory.Item"}
        )
        assert offered["can_print"] is True
        await call(packer, "POST", f"{API}/preview", status=403, json=shop.request())
        await connection.execute(
            "UPDATE inventory.item SET owner_id = $1 WHERE id = $2",
            packer["user_id"],
            uuid.UUID(shop.items[0]),
        )
        await call(packer, "POST", f"{API}/preview", status=200, json=shop.request())
    finally:
        await connection.execute("DELETE FROM meta.permission WHERE role = $1", role)


async def test_labels_themselves_need_the_print_right(shop: Shop) -> None:
    await shop.set_rights("labels.LabelTemplate", "Stock User", "read")
    for route, body in (("preview", shop.request()), ("jobs", shop.request())):
        await call(shop.worker, "POST", f"{API}/{route}", status=403, json=body)
    await call(shop.worker, "GET", f"{API}/jobs", status=403)
    offered = await call(shop.worker, "GET", f"{API}/templates", status=200)
    assert {template["can_print"] for template in offered} == {False}


async def test_file_is_for_the_person_who_printed(shop: Shop) -> None:
    job = await queued(shop)
    await run_job(shop.tenant_id, job)
    colleague = await add_member(shop.admin_connection, shop.tenant_id, "Stock User")
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=200)
    for route in (f"{API}/jobs/{job}", f"{API}/jobs/{job}/file"):
        await call(colleague, "GET", route, status=404)
    assert await call(colleague, "GET", f"{API}/jobs", status=200) == []
    # Whoever manages templates sees the log entry, not the file.
    seen = await call(shop.boss, "GET", f"{API}/jobs", status=200)
    assert [(entry["id"], entry["own"]) for entry in seen] == [(job, False)]
    await call(shop.boss, "GET", f"{API}/jobs/{job}/file", status=404)


async def test_a_file_the_storage_lost_is_told_in_the_app(shop: Shop) -> None:
    job = await queued(shop)
    await run_job(shop.tenant_id, job)
    settings = s3_settings_from_env()
    key = await shop.admin_connection.fetchval(
        "SELECT result_key FROM labels.print_job WHERE id = $1", uuid.UUID(job)
    )
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)
    lost = await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=404)
    assert lost["details"] == {"reason": "file_missing"}


async def test_log_names_only_readable_documents(shop: Shop) -> None:
    await queued(shop)
    await shop.set_rights("inventory.Item", "Tenant Admin")
    [entry] = await call(shop.boss, "GET", f"{API}/jobs", status=200)
    assert (entry["document_count"], entry["documents"]) == (1, [])


@pytest.mark.parametrize("change", ["field", "linked", "row", "print", "module"])
async def test_file_closes_when_a_right_is_taken_away(shop: Shop, change: str) -> None:
    rows = [{"document_id": shop.entry, "row_id": shop.lines[0]}]
    job = await queued(shop, **ENTRY, rows=rows)
    await run_job(shop.tenant_id, job)
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=200)
    if change == "field":
        await shop.hide_field("inventory.Item", "item_name")
    elif change == "linked":
        condition = {"field": "warehouse_name", "op": "=", "value": "none"}
        await shop.hide_rows("inventory.Warehouse", "Stock User", condition)
    elif change == "row":
        condition = {"field": "entry_type", "op": "=", "value": "Issue"}
        await shop.hide_rows("inventory.StockEntry", "Stock User", condition)
    elif change == "module":
        await shop.admin_connection.execute(
            "UPDATE meta.tenant_module SET state = 'disabled'"
            " WHERE tenant_id = $1 AND module = 'inventory'",
            shop.tenant_id,
        )
    else:
        await shop.set_rights("inventory.StockEntry", "Stock User", "read")
    await call(shop.worker, "GET", f"{API}/jobs/{job}/file", status=404)


async def test_other_tenant_sees_nothing(shop: Shop, other_shop: Shop) -> None:
    made = await call(
        shop.boss,
        "POST",
        f"{API}/templates",
        status=201,
        json={
            "title": "Secret",
            "entity": "inventory.Item",
            "definition": {
                "elements": [{"id": "n", "type": "field", "value": "doc.name", "width": 9}]
            },
        },
    )
    job = await queued(shop)
    await run_job(shop.tenant_id, job)
    stranger = other_shop.boss
    titles = [t["title"] for t in await call(stranger, "GET", f"{API}/templates", status=200)]
    assert "Secret" not in titles
    await call(stranger, "GET", f"{API}/templates/{made['key']}", status=404)
    assert await call(stranger, "GET", f"{API}/jobs", status=200) == []
    for route in (f"{API}/jobs/{job}", f"{API}/jobs/{job}/file"):
        await call(stranger, "GET", route, status=404)
    foreign = (
        {"rows": [{"document_id": shop.items[0]}]},
        {"stock_id": shop.stocks["roll-50x30"]},
        {"template": made["key"]},
    )
    for change in foreign:
        for route in ("preview", "jobs"):
            request = other_shop.request(**change)
            await call(stranger, "POST", f"{API}/{route}", status=404, json=request)


async def test_changes_stay_in_the_tenant(shop: Shop, other_shop: Shop) -> None:
    path = f"{API}/templates/inventory.item"
    detail = await call(shop.boss, "GET", path, status=200)
    detail["definition"]["elements"][0]["font_size"] = 17
    body = {"title": "x", "entity": "inventory.Item", "definition": detail["definition"]}
    await call(shop.boss, "PUT", path, status=200, json=body)
    theirs = await call(other_shop.boss, "GET", path, status=200)
    assert theirs["definition"]["elements"][0]["font_size"] == 12
    assert theirs["changed"] is False


async def test_menu_opens_the_label_pages(shop: Shop) -> None:
    """The template page replaces the raw list of its entity."""
    menu = await call(shop.worker, "GET", "/api/v1/meta/navigation", status=200)
    assert {entry["path"] for entry in menu["navigation"] if "labels" in entry["path"]} == {
        "/labels/templates",
        "/app/labels.LabelStock",
        "/labels/jobs",
    }


async def test_menu_hides_the_label_pages_without_the_right(shop: Shop) -> None:
    """The print log has no entity of its own; it opens with the right on templates."""
    stranger = await add_member(
        shop.admin_connection, shop.tenant_id, f"Visitor {uuid.uuid4().hex}"
    )
    menu = await call(stranger, "GET", "/api/v1/meta/navigation", status=200)
    assert [entry for entry in menu["navigation"] if "labels" in entry["path"]] == []
