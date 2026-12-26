"""A finished file is only for people who may still see what it shows (issue #461)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import asyncpg
import pytest
from printing_helpers import (
    ADMIN_DSN,
    CUSTOMER,
    Person,
    Shop,
    close_shop,
    open_shop,
    restricted_field,
    without_right,
    work,
)

pytestmark = pytest.mark.db

#: Print a customer as a person; returns how to ask for the file with an expected status.
type Printed = Callable[[Shop, Person, str], Awaitable[Callable[[int], Awaitable[Any]]]]


async def _single(shop: Shop, person: Person, document_id: str) -> Any:
    made = await shop.format()
    job = await shop.print(person, made["id"], document_id)
    await work(shop.tenant_id, job["job_id"])
    return lambda status: shop.job(person, job["job_id"], status=status)


async def _batch(shop: Shop, person: Person, document_id: str) -> Any:
    await shop.format()
    other = await shop.customer("Another")
    batch = await shop.render_batch(person, [other["id"], document_id])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    return lambda status: shop.batch(person, batch["batch_id"], status=status)


async def _list(shop: Shop, person: Person, _document_id: str) -> Any:
    batch = await shop.render_list(person)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    return lambda status: shop.batch(person, batch["batch_id"], status=status)


@pytest.mark.parametrize("print_as", [_single, _batch, _list])
async def test_lost_rights_take_the_file_away(shop: Shop, print_as: Printed) -> None:
    customer = await shop.customer(phone="+36 1 234 5678")
    ask = await print_as(shop, shop.seller, customer["id"])
    assert (await ask(200))["download_url"]
    async with restricted_field(shop.db, "phone"):
        await ask(404)
    async with without_right(shop.db, "can_print"):
        await ask(404)
    async with without_right(shop.db, "can_read"):
        await ask(404)
    assert (await ask(200))["download_url"]


@pytest.mark.parametrize("print_as", [_single, _batch, _list])
async def test_a_deleted_document_takes_the_file_away(shop: Shop, print_as: Printed) -> None:
    customer = await shop.customer(phone="+36 1 234 5678")
    ask = await print_as(shop, shop.seller, customer["id"])
    await shop.db.execute(
        "UPDATE crm.customer SET deleted_at = now() WHERE tenant_id = $1 AND id = $2",
        shop.tenant_id,
        customer["id"],
    )
    await ask(404)


@pytest.mark.parametrize("print_as", [_single, _batch, _list])
async def test_an_edited_document_keeps_its_file(shop: Shop, print_as: Printed) -> None:
    """The file shows the document as it was: an edit is no loss of rights."""
    customer = await shop.customer(phone="+36 1 234 5678")
    ask = await print_as(shop, shop.seller, customer["id"])
    await shop.call(
        shop.admin,
        "PATCH",
        f"/api/v1/resource/{CUSTOMER}/{customer['id']}",
        status=200,
        json={"phone": "", "version": customer["version"]},
    )
    assert (await ask(200))["download_url"]


async def test_a_field_hidden_since_the_print_makes_a_new_print(shop: Shop) -> None:
    customer = await shop.customer(phone="+36 1 234 5678")
    made = await shop.format(template="<p>{{ doc.customer_name }} {{ doc.phone|default('') }}</p>")
    job = await shop.print(shop.seller, made["id"], customer["id"])
    await work(shop.tenant_id, job["job_id"])
    async with restricted_field(shop.db, "phone"):
        again = await shop.print(shop.seller, made["id"], customer["id"])
        assert again["job_id"] != job["job_id"]
        await work(shop.tenant_id, again["job_id"])
        assert (await shop.job(shop.seller, again["job_id"]))["status"] == "done"
        key = await shop.db.fetchval(
            "SELECT pdf_key FROM printing.print_job WHERE id = $1::text::uuid", again["job_id"]
        )
        assert b"234 5678" not in await shop.printed(key)


async def test_another_tenant_never_finds_the_print(shop: Shop) -> None:
    customer = await shop.customer()
    made = await shop.format()
    job = await shop.print(shop.seller, made["id"], customer["id"])
    await work(shop.tenant_id, job["job_id"])
    db = await asyncpg.connect(ADMIN_DSN)
    other = await open_shop(db)
    try:
        await other.job(other.admin, job["job_id"], status=404)
    finally:
        await close_shop(other)
        await db.close()


async def test_a_list_goes_when_one_of_its_rows_is_gone(shop: Shop) -> None:
    kept, deleted = await shop.customer("Kept"), await shop.customer("Deleted")
    batch = await shop.render_list(shop.seller)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    assert (await shop.batch(shop.seller, batch["batch_id"]))["total"] == 2
    await shop.db.execute(
        "UPDATE crm.customer SET deleted_at = now() WHERE tenant_id = $1 AND id = $2",
        shop.tenant_id,
        deleted["id"],
    )
    await shop.batch(shop.seller, batch["batch_id"], status=404)
    assert kept["id"] != deleted["id"]


async def test_a_batch_belongs_to_the_person_who_asked(shop: Shop) -> None:
    customer = await shop.customer()
    await shop.format()
    batch = await shop.render_batch(shop.seller, [customer["id"]])
    for _ in ("queued", "done"):
        await shop.batch(shop.other_seller, batch["batch_id"], status=404)
        await shop.batch(shop.seller, batch["batch_id"])
        await shop.batch(shop.admin, batch["batch_id"])
        await work(shop.tenant_id, batch["batch_id"], batch=True)
    assert (await shop.batch(shop.seller, batch["batch_id"]))["status"] == "done"


async def test_download_links_last_five_minutes(shop: Shop) -> None:
    customer = await shop.customer()
    single = await _single(shop, shop.seller, customer["id"])
    batch = await shop.render_batch(shop.seller, [customer["id"]])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    for finished in (await single(200), await shop.batch(shop.seller, batch["batch_id"])):
        query = parse_qs(urlsplit(finished["download_url"]).query)
        assert 0 < int(query["Expires"][0]) - time.time() <= 300
