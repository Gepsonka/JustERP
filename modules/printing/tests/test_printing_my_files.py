"""Prints on the page "My files", and the notice that leads there (issue #524)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from erp_core.storage import get_s3_client, s3_settings_from_env
from erp_core.testing import clear_module_enabled_cache
from printing_helpers import Person, Shop, attempt, restricted_field, without_right, work

pytestmark = pytest.mark.db

MY_FILES = "/api/v1/my-files"


async def _files(shop: Shop, person: Person) -> list[dict[str, Any]]:
    answer = await shop.call(person, "GET", MY_FILES, status=200)
    assert answer["incomplete"] is False
    items: list[dict[str, Any]] = answer["items"]
    return items


async def _download(shop: Shop, person: Person, file: dict[str, Any], *, status: int) -> Any:
    path = f"{MY_FILES}/{file['module']}/{file['id']}/download"
    return await shop.call(person, "GET", path, status=status)


async def test_a_person_finds_their_prints_the_newest_first(shop: Shop) -> None:
    await shop.format(is_default=True)
    print_format = (await shop.call(shop.admin, "GET", _FORMATS, status=200))[0]
    acme, beta = await shop.customer("Acme"), await shop.customer("Beta")
    single = await shop.print(shop.seller, print_format["id"], acme["id"])
    await work(shop.tenant_id, single["job_id"])
    packed = await shop.render_batch(shop.seller, [acme["id"], beta["id"]], mode="zip")
    await work(shop.tenant_id, packed["batch_id"], batch=True)
    waiting = await shop.render_list(shop.seller)

    files = await _files(shop, shop.seller)
    assert [file["id"] for file in files] == [
        waiting["batch_id"],
        packed["batch_id"],
        single["job_id"],
    ]
    told = ("kind", "state", "record_type", "name", "format", "available_until", "repeatable")
    assert [tuple(file[key] for key in told) for file in files] == [
        ("Printed list", "waiting", "Customer", None, "pdf", None, False),
        ("2 documents in a ZIP file", "ready", "Customer", None, "zip", None, False),
        ("Printed document", "ready", "Customer", acme["name"], "pdf", None, False),
    ]
    await shop.db.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", shop.tenant_id
    )
    assert [file["kind"] for file in await _files(shop, shop.seller)] == [
        "Nyomtatott lista",
        "2 dokumentum ZIP-fájlban",
        "Nyomtatott dokumentum",
    ]

    # A print of one document can be made again from there.
    assert [file["document_id"] for file in files] == [None, None, acme["id"]]

    # Nobody else's page shows them, the administrator's neither.
    for person in (shop.other_seller, shop.admin):
        assert await _files(shop, person) == []
        for file in files:
            await _download(shop, person, file, status=404)

    await _download(shop, shop.seller, files[0], status=404)  # Not finished.
    for file in files[1:]:
        assert (await _download(shop, shop.seller, file, status=200))["url"].startswith("http")
    path = f"{MY_FILES}/printing/{single['job_id']}/repeat"
    await shop.call(shop.seller, "POST", path, status=404)


async def test_a_print_goes_with_the_rights_to_what_it_shows(shop: Shop) -> None:
    await shop.format(is_default=True)
    print_format = (await shop.call(shop.admin, "GET", _FORMATS, status=200))[0]
    acme = await shop.customer("Acme")
    single = await shop.print(shop.seller, print_format["id"], acme["id"])
    await work(shop.tenant_id, single["job_id"])
    listed = await shop.render_list(shop.seller)
    await work(shop.tenant_id, listed["batch_id"], batch=True)
    files = await _files(shop, shop.seller)
    async with without_right(shop.db, "can_print"):
        for file in files:
            await _download(shop, shop.seller, file, status=404)
    async with restricted_field(shop.db, "phone"):
        await _download(shop, shop.seller, files[0], status=404)  # The list has the column.
    for file in files:
        await _download(shop, shop.seller, file, status=200)


async def test_a_print_the_storage_lost_is_told_in_the_app_and_made_anew(shop: Shop) -> None:
    await shop.format(is_default=True)
    print_format = (await shop.call(shop.admin, "GET", _FORMATS, status=200))[0]
    acme = await shop.customer("Acme")
    single = await shop.print(shop.seller, print_format["id"], acme["id"])
    await work(shop.tenant_id, single["job_id"])
    kept = await shop.print(shop.seller, print_format["id"], acme["id"])
    assert (kept["job_id"], kept["status"]) == (single["job_id"], "done")

    settings = s3_settings_from_env()
    key = await shop.db.fetchval(
        "SELECT pdf_key FROM printing.print_job WHERE id = $1", UUID(single["job_id"])
    )
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)
    [file] = await _files(shop, shop.seller)
    lost = await _download(shop, shop.seller, file, status=404)
    assert lost["details"] == {"reason": "file_missing"}
    path = f"/api/v1/m/printing/jobs/{single['job_id']}"
    assert (await shop.call(shop.seller, "GET", path, status=200))["download_url"] is None
    # Without this everybody would get the lost file until the document changes.
    anew = await shop.print(shop.seller, print_format["id"], acme["id"])
    assert (anew["status"], anew["job_id"] != single["job_id"]) == ("queued", True)
    await work(shop.tenant_id, anew["job_id"])
    assert (await _files(shop, shop.seller))[0]["state"] == "ready"


async def test_a_failed_print_says_why(shop: Shop) -> None:
    created = await shop.format("Broken", template="{{ 1 / 0 }}")
    job = await shop.print(shop.seller, created["id"], (await shop.customer())["id"])
    await attempt(shop.tenant_id, job["job_id"])
    [file] = await _files(shop, shop.seller)
    assert file["state"] == "failed"
    assert file["problem"]
    assert "printing." not in file["problem"]


@pytest.mark.parametrize(
    ("language", "subject", "text"),
    [
        ("en", "Your print is ready", "2 documents are ready to download."),
        ("hu", "Elkészült a nyomtatás", "2 dokumentum letölthető."),
    ],
)
async def test_the_notice_about_a_finished_batch_leads_to_the_page(
    shop: Shop, language: str, subject: str, text: str
) -> None:
    await shop.db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'notifications', 'enabled')",
        shop.tenant_id,
    )
    await shop.db.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, language) VALUES ($1, $2, $3)"
        " ON CONFLICT (tenant_id, user_id) DO UPDATE SET language = excluded.language",
        shop.tenant_id,
        shop.seller.user_id,
        language,
    )
    clear_module_enabled_cache()
    try:
        await shop.format(is_default=True)
        ids = [(await shop.customer(name))["id"] for name in ("Acme", "Beta")]
        batch = await shop.render_batch(shop.seller, ids)
        await work(shop.tenant_id, batch["batch_id"], batch=True)
        notices = await shop.db.fetch(
            "SELECT user_id, template, subject, body_text, link_page"
            " FROM notifications.notification WHERE tenant_id = $1",
            shop.tenant_id,
        )
        assert [tuple(notice) for notice in notices] == [
            (shop.seller.user_id, "print_batch_done", subject, text, "/app/files")
        ]
    finally:
        for table in ("notifications.notification", "core.tenant_member"):
            await shop.db.execute(f"DELETE FROM {table} WHERE tenant_id = $1", shop.tenant_id)  # noqa: S608


_FORMATS = "/api/v1/m/printing/formats?entity=crm.Customer"
