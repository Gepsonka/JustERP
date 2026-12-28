"""Printing end to end: rows, preview, the worker job, limits and the log."""

from __future__ import annotations

import base64
import io
import json
import socket
import time
import uuid
from typing import Any

import pytest
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_labels import jobs
from erp_worker.runner import HandlerContext
from labels_helpers import API, Shop, call, pdf_text, print_file, read_zpl, run_job, scan
from PIL import Image, ImageChops
from pypdf import PdfReader

pytestmark = pytest.mark.db


def picture(preview: dict[str, Any]) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(preview["image"])))


def issues(preview: dict[str, Any]) -> list[tuple[str, str, int | None]]:
    return [(i["code"], i["element"], i["row"]) for i in preview["issues"]]


async def add_template(shop: Shop, *elements: dict[str, Any], **more: Any) -> str:
    """A template of the tenant; returns its key."""
    body = {
        "title": more.pop("title", "Own"),
        "entity": more.pop("entity", "inventory.Item"),
        "definition": {"elements": list(elements), **more},
    }
    made = await call(shop.boss, "POST", f"{API}/templates", status=201, json=body)
    return str(made["key"])


FIELD = {"type": "field", "anchor_x": "stretch", "height": 6, "font_size": 8}
QR = {"type": "barcode", "symbology": "qr", "width": 20, "height": 20, "y": 8}


# -- What to print --------------------------------------------------------------


async def test_items_give_one_row_each_in_the_given_order(shop: Shop) -> None:
    body = {
        "entity": "inventory.Item",
        "template": "inventory.item",
        "document_ids": [shop.items[1], shop.items[0]],
    }
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    assert [(r["document_id"], r["row_id"], r["copies"]) for r in found["rows"]] == [
        (shop.items[1], None, 1),
        (shop.items[0], None, 1),
    ]
    assert found["rows"][0]["title"].startswith("Őszi űrszelvény")


async def test_filtered_list_gives_its_rows(shop: Shop) -> None:
    body = {
        "entity": "inventory.Item",
        "template": "inventory.item",
        "filters": json.dumps({"field": "item_code", "op": "=", "value": "ANYA-2"}),
    }
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    assert [row["document_id"] for row in found["rows"]] == [shop.items[1]]


async def test_stock_entry_gives_its_lines_with_the_quantity_rounded_up(shop: Shop) -> None:
    body = {
        "entity": "inventory.StockEntry",
        "template": "inventory.stock_entry",
        "document_ids": [shop.entry],
    }
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    assert [(r["row_id"], r["copies"]) for r in found["rows"]] == [
        (shop.lines[0], 3),
        (shop.lines[1], 3),
    ]
    assert found["rows"][1]["title"].endswith(" / 2: Őszi űrszelvény shop")


async def test_suggested_copies_stay_within_the_limit(shop: Shop) -> None:
    await shop.admin_connection.execute(
        "UPDATE inventory.stock_entry_line SET qty = 1000.5 WHERE id = $1", uuid.UUID(shop.lines[0])
    )
    body = {
        "entity": "inventory.StockEntry",
        "template": "inventory.stock_entry",
        "document_ids": [shop.entry],
    }
    found = await call(shop.worker, "POST", f"{API}/rows", status=200, json=body)
    assert [row["copies"] for row in found["rows"]] == [found["max_copies"], 3] == [1000, 3]


# -- Preview and file -----------------------------------------------------------


async def test_worker_prints_an_item_as_pdf(shop: Shop) -> None:
    rows = [{"document_id": item, "copies": 2} for item in shop.items]
    data = await print_file(shop, shop.worker, rows=rows)
    assert len(PdfReader(io.BytesIO(data)).pages) == 4
    first, last = pdf_text(data), pdf_text(data, 3)
    assert "Tűzőkapocs shop" in first
    assert "CSAV-1" in first
    assert "Őszi űrszelvény shop" in last
    assert "ANYA-2" in last


async def test_stock_entry_label_shows_item_and_warehouse(shop: Shop) -> None:
    data = await print_file(
        shop,
        shop.worker,
        entity="inventory.StockEntry",
        template="inventory.stock_entry",
        rows=[{"document_id": shop.entry, "row_id": shop.lines[1], "copies": 1}],
    )
    text = pdf_text(data)
    assert "Őszi űrszelvény shop" in text
    assert "To: Belső shop" in text
    assert "ANYA-2" in text


async def test_zpl_file_is_what_the_preview_showed(shop: Shop) -> None:
    request = shop.request(format="zpl", dpi=203)
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    data = await print_file(shop, shop.worker, format="zpl", dpi=203)
    [(printed, copies)] = read_zpl(data)
    shown = picture(preview).convert("L")
    assert copies == 1
    assert ImageChops.difference(printed.convert("L"), shown).getbbox() is None
    assert scan(shown) == [("Code128", "CSAV-1")]


async def test_preview_checks_every_row_not_only_the_shown_one(shop: Shop) -> None:
    key = await add_template(
        shop, {**FIELD, "id": "name", "value": "doc.item_name", "width": 0, "font_size": 24}
    )
    rows = [{"document_id": item} for item in shop.items]
    request = shop.request(template=key, rows=rows, show=1)
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert issues(preview) == [("overflow", "name", 0), ("overflow", "name", 1)]


async def test_preview_shows_the_row_that_was_asked_for(shop: Shop) -> None:
    rows = [{"document_id": item} for item in shop.items]
    for show, code in enumerate(("CSAV-1", "ANYA-2")):
        request = shop.request(rows=rows, show=show)
        preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
        assert scan(picture(preview)) == [("Code128", code)]


async def test_print_language_follows_the_tenant(shop: Shop) -> None:
    await shop.admin_connection.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", shop.tenant_id
    )
    key = await add_template(
        shop,
        {
            **FIELD,
            "id": "qty",
            "value": "doc.qty",
            "prefix": {"en": "Qty ", "hu": "Mennyiség "},
        },
        {**FIELD, "id": "kind", "value": "doc.parent.entry_type", "y": 6},
        {**FIELD, "id": "day", "value": "doc.parent.posting_date", "y": 12},
        entity="inventory.StockEntry",
        rows="lines",
    )
    data = await print_file(
        shop,
        shop.worker,
        entity="inventory.StockEntry",
        template=key,
        rows=[{"document_id": shop.entry, "row_id": shop.lines[1]}],
    )
    text = pdf_text(data)
    assert "Mennyiség 2,5" in text
    assert "2026. dec. 20." in text


async def test_label_does_not_depend_on_who_prints(shop: Shop) -> None:
    """The label is read by others: the goods get the company's language."""
    await shop.admin_connection.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, language) VALUES ($1, $2, 'hu')"
        " ON CONFLICT (tenant_id, user_id) DO UPDATE SET language = 'hu'",
        shop.tenant_id,
        shop.worker["user_id"],
    )
    key = await add_template(
        shop, {**FIELD, "id": "to", "value": "doc.uom", "prefix": {"en": "To: ", "hu": "Címzett: "}}
    )
    data = await print_file(shop, shop.worker, template=key)
    assert "To: db" in pdf_text(data)
    [logged] = await call(shop.worker, "GET", f"{API}/jobs", status=200)
    assert logged["template"] == "Own"


async def test_barcode_value_is_for_machines(shop: Shop) -> None:
    await shop.admin_connection.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", shop.tenant_id
    )
    key = await add_template(
        shop,
        {**QR, "id": "qty", "value": "doc.qty"},
        entity="inventory.StockEntry",
        rows="lines",
    )
    request = shop.request(
        entity="inventory.StockEntry",
        template=key,
        rows=[{"document_id": shop.entry, "row_id": shop.lines[1]}],
    )
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert scan(picture(preview)) == [("QRCode", "2.5")]


async def test_barcode_value_is_never_shortened(shop: Shop) -> None:
    key = await add_template(
        shop, {**QR, "id": "note", "value": "doc.description", "width": 48, "height": 48, "y": 1}
    )
    request = shop.request(template=key, stock_id=shop.stocks["roll-100x50"])

    async def preview(note: str) -> dict[str, Any]:
        await shop.admin_connection.execute(
            "UPDATE inventory.item SET description = $1 WHERE id = $2",
            note,
            uuid.UUID(shop.items[0]),
        )
        shown: dict[str, Any] = await call(
            shop.worker, "POST", f"{API}/preview", status=200, json=request
        )
        return shown

    longest = "".join(f"{number:05}" for number in range(100))
    shown = await preview(longest)
    assert (issues(shown), scan(picture(shown))) == ([], [("QRCode", longest)])
    assert issues(await preview(f"{longest}1")) == [("barcode_too_long", "note", 0)]


async def test_partly_used_sheet(shop: Shop) -> None:
    sheet = shop.stocks["a4-21"]
    data = await print_file(
        shop,
        shop.worker,
        stock_id=sheet,
        start=21,
        rows=[{"document_id": shop.items[0], "copies": 2}],
    )
    assert len(PdfReader(io.BytesIO(data)).pages) == 2
    refused = await call(
        shop.worker, "POST", f"{API}/jobs", status=400, json=shop.request(stock_id=sheet, start=22)
    )
    assert "between 1 and 21" in refused["detail"]


# -- Refusals and limits --------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"format": "zpl", "dpi": 203, "stock_id": "a4-21"}, "label rolls"),
        ({"format": "zpl"}, "203 or 300 dpi"),
        ({"start": 2}, "only sheets"),
    ],
)
async def test_impossible_combinations(shop: Shop, change: dict[str, Any], message: str) -> None:
    if "stock_id" in change:
        change = {**change, "stock_id": shop.stocks[change["stock_id"]]}
    for route in ("preview", "jobs"):
        refused = await call(
            shop.worker, "POST", f"{API}/{route}", status=400, json=shop.request(**change)
        )
        assert message in refused["detail"]


async def test_wrong_ean_is_not_printed(shop: Shop) -> None:
    key = await add_template(
        shop,
        {
            "id": "ean",
            "type": "barcode",
            "symbology": "ean13",
            "value": "doc.item_code",
            "width": 40,
            "height": 15,
        },
    )
    request = shop.request(template=key)
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert issues(preview) == [("ean13_digits", "ean", 0)]
    refused = await call(shop.worker, "POST", f"{API}/jobs", status=400, json=request)
    assert refused["detail"].startswith("1 label cannot be printed")
    assert "ean" in refused["errors"][0]["message"]
    count = "SELECT count(*) FROM labels.print_job WHERE tenant_id = $1"
    assert await shop.admin_connection.fetchval(count, shop.tenant_id) == 0


async def test_number_of_labels_is_limited(shop: Shop) -> None:
    one = {"document_id": shop.items[0]}
    too_many = shop.request(rows=[{**one, "copies": 1001}])
    await call(shop.worker, "POST", f"{API}/jobs", status=422, json=too_many)
    together = shop.request(rows=[{**one, "copies": 1000}] * 6)
    refused = await call(shop.worker, "POST", f"{API}/jobs", status=400, json=together)
    assert "5000 labels" in refused["detail"]
    rows = shop.request(rows=[one] * 501)
    await call(shop.worker, "POST", f"{API}/jobs", status=422, json=rows)


async def test_long_list_is_refused_not_cut(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("erp_labels.api.MAX_ROWS", 1)
    body = {"entity": "inventory.Item", "template": "inventory.item"}
    refused = await call(shop.worker, "POST", f"{API}/rows", status=400, json=body)
    assert "more than 1 different labels" in refused["detail"].lower()
    lines = {
        "entity": "inventory.StockEntry",
        "template": "inventory.stock_entry",
        "document_ids": [shop.entry],
    }
    await call(shop.worker, "POST", f"{API}/rows", status=400, json=lines)


async def test_disabled_template_does_not_print(shop: Shop) -> None:
    detail = await call(shop.boss, "GET", f"{API}/templates/inventory.item", status=200)
    body = {
        "title": "x",
        "entity": "inventory.Item",
        "definition": detail["definition"],
        "disabled": True,
    }
    await call(shop.boss, "PUT", f"{API}/templates/inventory.item", status=200, json=body)
    await call(shop.worker, "POST", f"{API}/jobs", status=404, json=shop.request())


async def test_disabled_size_does_not_print(shop: Shop) -> None:
    await shop.admin_connection.execute(
        "UPDATE labels.label_stock SET disabled = true WHERE id = $1",
        uuid.UUID(shop.stocks["roll-50x30"]),
    )
    for route in ("preview", "jobs"):
        refused = await call(shop.worker, "POST", f"{API}/{route}", status=400, json=shop.request())
        assert "is disabled" in refused["detail"]


async def test_deleted_field_is_reported(shop: Shop) -> None:
    await shop.customize(
        "inventory.Item", "custom_field", {"name": "shelf", "type": "data", "label": "Shelf"}
    )
    key = await add_template(
        shop,
        {**FIELD, "id": "name", "value": "doc.item_name", "min_font_size": 4},
        {**FIELD, "id": "shelf", "value": "doc.shelf", "y": 8},
    )
    request = shop.request(template=key)
    assert issues(await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)) == []
    await shop.admin_connection.execute(
        "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'custom_field'",
        shop.tenant_id,
    )
    invalidate_all_cached()
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert issues(preview) == [("field_missing", "shelf", 0)]
    assert preview["issues"][0]["params"] == {"field": "shelf"}


async def test_deleted_field_of_the_document_of_a_line_is_reported(shop: Shop) -> None:
    await shop.customize(
        "inventory.StockEntry", "custom_field", {"name": "dock", "type": "data", "label": "Dock"}
    )
    key = await add_template(
        shop,
        {**FIELD, "id": "kind", "value": "doc.parent.entry_type"},
        {**FIELD, "id": "dock", "value": "doc.parent.dock", "y": 8},
        entity="inventory.StockEntry",
        rows="lines",
    )
    request = shop.request(
        entity="inventory.StockEntry",
        template=key,
        rows=[{"document_id": shop.entry, "row_id": shop.lines[0]}],
    )
    assert issues(await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)) == []
    await shop.admin_connection.execute(
        "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'custom_field'",
        shop.tenant_id,
    )
    invalidate_all_cached()
    preview = await call(shop.worker, "POST", f"{API}/preview", status=200, json=request)
    assert issues(preview) == [("field_missing", "dock", 0)]


async def test_removed_line_stops_the_print(shop: Shop) -> None:
    """Fewer labels than asked for would be noticed only at the shelf."""
    await shop.admin_connection.execute(
        "DELETE FROM inventory.stock_entry_line WHERE id = $1", uuid.UUID(shop.lines[1])
    )
    request = shop.request(
        entity="inventory.StockEntry",
        template="inventory.stock_entry",
        rows=[{"document_id": shop.entry, "row_id": line} for line in shop.lines],
    )
    for route in ("preview", "jobs"):
        refused = await call(shop.worker, "POST", f"{API}/{route}", status=404, json=request)
        assert "no longer in its document" in refused["detail"]
    count = "SELECT count(*) FROM labels.print_job WHERE tenant_id = $1"
    assert await shop.admin_connection.fetchval(count, shop.tenant_id) == 0


async def test_hopeless_print_is_refused_at_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("erp_labels.limits._MAX_MARKS", 20)
    refused = await call(shop.worker, "POST", f"{API}/jobs", status=400, json=shop.request())
    assert "too much work" in refused["detail"]
    count = "SELECT count(*) FROM labels.print_job WHERE tenant_id = $1"
    assert await shop.admin_connection.fetchval(count, shop.tenant_id) == 0


async def test_one_person_cannot_fill_the_queue(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("erp_labels.api._MAX_WAITING", 2)
    made = [
        await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
        for _ in range(2)
    ]
    refused = await call(shop.worker, "POST", f"{API}/jobs", status=409, json=shop.request())
    assert "2 of your prints are still waiting" in refused["detail"]
    await call(shop.boss, "POST", f"{API}/jobs", status=202, json=shop.request())
    await run_job(shop.tenant_id, made[0]["id"])
    await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())


async def test_without_storage_printing_says_why(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    from erp_core.modules.features import invalidate_feature_cache

    monkeypatch.setenv("S3_ENDPOINT_URL", "")
    invalidate_feature_cache()
    try:
        refused = await call(shop.worker, "POST", f"{API}/jobs", status=503, json=shop.request())
        assert "S3" in refused["detail"]
        # Looking still works.
        await call(shop.worker, "POST", f"{API}/preview", status=200, json=shop.request())
    finally:
        invalidate_feature_cache()


# -- The job --------------------------------------------------------------------


async def test_job_is_the_log_of_who_printed_what(shop: Shop) -> None:
    rows = [{"document_id": item, "copies": 2} for item in shop.items]
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request(rows=rows))
    assert job["status"] == "queued"
    await run_job(shop.tenant_id, job["id"])
    done = await call(shop.worker, "GET", f"{API}/jobs/{job['id']}", status=200)
    assert (done["status"], done["labels"], done["document_count"]) == ("done", 4, 2)
    # Shipped templates are named in the language of whoever reads the log.
    assert done["template"] == {"en": "Item label", "hu": "Cikkcímke"}
    assert done["stock"] == "50 x 30 mm"
    assert done["requested_by"] == "Labels Stock User"
    assert {doc["id"] for doc in done["documents"]} == set(shop.items)
    assert done["size"] > 0
    assert done["finished_at"]
    assert done["own"]


async def test_finished_job_keeps_no_values(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    pinned = "SELECT pinned::text FROM labels.print_job WHERE id = $1"
    job_id = uuid.UUID(job["id"])
    assert "CSAV-1" in await shop.admin_connection.fetchval(pinned, job_id)
    await run_job(shop.tenant_id, job["id"])
    assert await shop.admin_connection.fetchval(pinned, job_id) == "{}"


async def test_an_anonymization_ends_the_waiting_prints_of_its_tenant(
    shop: Shop, other_shop: Shop
) -> None:
    """Whoever is anonymized can be on the label of any record, so all of them end."""
    waiting, elsewhere, finished = [
        await call(place.worker, "POST", f"{API}/jobs", status=202, json=place.request())
        for place in (shop, other_shop, shop)
    ]
    assert (await run_job(shop.tenant_id, finished["id"]))["status"] == "done"
    async with engine_transaction_for_job(tenant_id=shop.tenant_id, pool=await get_pool()) as tx:
        await jobs.end_waiting(tx.connection, tenant_id=shop.tenant_id)
    rows = await shop.admin_connection.fetch(
        "SELECT id::text, status, error, pinned::text FROM labels.print_job"
        " WHERE tenant_id = ANY($1::uuid[])",
        [shop.tenant_id, other_shop.tenant_id],
    )
    jobs_now = {row["id"]: tuple(row)[1:] for row in rows}
    assert jobs_now[waiting["id"]] == ("failed", "expired", "{}")
    assert jobs_now[finished["id"]][0] == "done"
    assert jobs_now[elsewhere["id"]][0] == "queued"
    assert "CSAV-1" in jobs_now[elsewhere["id"]][2]
    # Its message comes later and finds nothing to do.
    assert await run_job(shop.tenant_id, waiting["id"]) == {"skipped": "already_claimed"}


async def test_no_print_starts_from_old_values_during_an_anonymization(shop: Shop) -> None:
    async with engine_transaction_for_job(tenant_id=shop.tenant_id, pool=await get_pool()) as tx:
        await jobs.end_waiting(tx.connection, tenant_id=shop.tenant_id)
        refused = await call(shop.worker, "POST", f"{API}/jobs", status=409, json=shop.request())
        assert refused["details"]["reason"] == "anonymizing"
    await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())


async def test_job_prints_what_was_there_when_it_was_requested(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    await shop.admin_connection.execute(
        "UPDATE inventory.item SET item_name = 'Changed' WHERE id = $1", uuid.UUID(shop.items[0])
    )
    stored: list[bytes] = []
    original = jobs._store
    try:
        jobs._store = lambda _key, data, _type: stored.append(data)
        await run_job(shop.tenant_id, job["id"])
    finally:
        jobs._store = original
    assert "Tűzőkapocs shop" in pdf_text(stored[0])


async def test_second_delivery_does_nothing(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    assert (await run_job(shop.tenant_id, job["id"]))["status"] == "done"
    assert await run_job(shop.tenant_id, job["id"]) == {"skipped": "already_claimed"}


async def test_deleted_job_prints_nothing(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    await shop.admin_connection.execute(
        "UPDATE labels.print_job SET deleted_at = now() WHERE id = $1", uuid.UUID(job["id"])
    )
    stored: list[str] = []
    monkeypatch.setattr(jobs, "_store", lambda key, *_: stored.append(key))
    assert await run_job(shop.tenant_id, job["id"]) == {"skipped": "already_claimed"}
    assert stored == []
    status = "SELECT status FROM labels.print_job WHERE id = $1"
    assert await shop.admin_connection.fetchval(status, uuid.UUID(job["id"])) == "queued"


async def test_label_that_cannot_print_fails_the_job(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    await shop.admin_connection.execute(
        "UPDATE labels.print_job SET pinned ="
        " jsonb_set(pinned, '{rows,0,values,item_code}', '\"Tűző\"') WHERE id = $1",
        uuid.UUID(job["id"]),
    )
    assert (await run_job(shop.tenant_id, job["id"]))["status"] == "failed"
    failed = await call(shop.worker, "GET", f"{API}/jobs/{job['id']}", status=200)
    assert failed["status"] == "failed"
    assert failed["error"] == "not_printable"
    await call(shop.worker, "GET", f"{API}/jobs/{job['id']}/file", status=404)


async def test_storage_failure_leaves_the_job_for_a_retry(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())

    def broken(*_: Any) -> None:
        raise ConnectionError("storage is down")

    with monkeypatch.context() as patched:
        patched.setattr(jobs, "_store", broken)
        with pytest.raises(ConnectionError):
            await run_job(shop.tenant_id, job["id"])
    waiting = await call(shop.worker, "GET", f"{API}/jobs/{job['id']}", status=200)
    assert waiting["status"] == "queued"
    assert (await run_job(shop.tenant_id, job["id"]))["status"] == "done"


async def failure(shop: Shop, job_id: str) -> str:
    """Why the job failed; also checks that it keeps no values."""
    job = await call(shop.worker, "GET", f"{API}/jobs/{job_id}", status=200)
    assert job["status"] == "failed"
    assert job["finished_at"]
    pinned = "SELECT pinned::text FROM labels.print_job WHERE id = $1"
    assert await shop.admin_connection.fetchval(pinned, uuid.UUID(job_id)) == "{}"
    return str(job["error"])


async def test_last_failed_attempt_ends_the_job(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())

    def broken(*_: Any) -> None:
        raise ConnectionError("storage is down")

    monkeypatch.setattr(jobs, "_store", broken)
    with pytest.raises(ConnectionError):
        await run_job(shop.tenant_id, job["id"], attempts=1)
    assert (await run_job(shop.tenant_id, job["id"], attempts=2))["status"] == "failed"
    assert await failure(shop, job["id"]) == "no_file"


async def test_silent_storage_fails_the_attempt(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    monkeypatch.setattr(jobs, "_STORE_SECONDS", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        monkeypatch.setenv("S3_ENDPOINT_URL", f"http://127.0.0.1:{silent.getsockname()[1]}")
        started = time.monotonic()
        await run_job(shop.tenant_id, job["id"], attempts=2)
        assert time.monotonic() - started < 5
    assert await failure(shop, job["id"]) == "no_file"


async def test_job_that_takes_too_long_fails_for_good(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    monkeypatch.setattr(jobs, "RENDER_SECONDS", -1)
    assert (await run_job(shop.tenant_id, job["id"]))["status"] == "failed"
    assert await failure(shop, job["id"]) == "too_heavy"


async def test_unreadable_template_fails_for_good(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    await shop.admin_connection.execute(
        "UPDATE labels.print_job SET pinned = jsonb_set(pinned, '{definition}', '{}')"
        " WHERE id = $1",
        uuid.UUID(job["id"]),
    )
    assert (await run_job(shop.tenant_id, job["id"]))["status"] == "failed"
    assert await failure(shop, job["id"]) == "not_printable"


async def test_forgotten_job_is_given_up(shop: Shop) -> None:
    """A worker that died, or an event that was lost, leaves nobody waiting."""
    old, young = [
        await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
        for _ in range(2)
    ]
    await shop.admin_connection.execute(
        "UPDATE labels.print_job SET created_at = now() - make_interval(mins => $2) WHERE id = $1",
        uuid.UUID(old["id"]),
        jobs.WAIT_MINUTES + 1,
    )
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=shop.tenant_id, pool=pool) as tx:
        await jobs.fail_forgotten(
            HandlerContext(
                tenant_id=shop.tenant_id, event_id=uuid.uuid4(), connection=tx.connection
            )
        )
    assert await failure(shop, old["id"]) == "expired"
    # Its event may still arrive.
    assert await run_job(shop.tenant_id, old["id"]) == {"skipped": "already_claimed"}
    assert (await run_job(shop.tenant_id, young["id"]))["status"] == "done"


async def test_audit_trail_holds_no_printed_value(shop: Shop) -> None:
    job = await call(shop.worker, "POST", f"{API}/jobs", status=202, json=shop.request())
    await run_job(shop.tenant_id, job["id"])
    rows = await shop.admin_connection.fetch(
        "SELECT row_to_json(c)::text AS entry FROM audit.change_log AS c"
        " WHERE tenant_id = $1 AND document_id = $2",
        shop.tenant_id,
        uuid.UUID(job["id"]),
    )
    entries = [row["entry"] for row in rows]
    assert len(entries) >= 2  # requested, done
    assert any('"done"' in entry for entry in entries)
    for value in ("CSAV-1", "Tűzőkapocs", "definition"):
        assert not any(value in entry for entry in entries)
