"""A print shows the titles of linked records to those who may read them (issue #526)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Final
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_printing.files import batch_pdf_key, batch_zip_key, pdf_key
from printing_helpers import API, CUSTOMER, Shop, restricted_field, without_right, work

pytestmark = pytest.mark.db

CONTACT: Final = "crm.Contact"
TEMPLATE: Final = (
    "{{ doc.contact_name }}{% if doc.customer|default('') in titles %}"
    " works for {{ titles[doc.customer] }}{% endif %}."
)


async def _contact(shop: Shop, name: str, customer: dict[str, Any]) -> dict[str, Any]:
    created: dict[str, Any] = await shop.call(
        shop.admin,
        "POST",
        f"/api/v1/resource/{CONTACT}",
        status=201,
        json={"contact_name": name, "customer": customer["id"]},
    )
    return created


async def _format(shop: Shop) -> str:
    made = await shop.format(
        f"Format {uuid4()}", entity=CONTACT, template=TEMPLATE, is_default=True
    )
    return str(made["id"])


@asynccontextmanager
async def _only_customers_called(shop: Shop, name: str) -> AsyncIterator[None]:
    """A record rule that lets sales managers read one customer only."""
    await shop.db.execute(
        "INSERT INTO meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 'print-links-test', $2, $3, $4::jsonb, TRUE)",
        CUSTOMER,
        ["Sales Manager"],
        ["read"],
        json.dumps({"field": "customer_name", "op": "=", "value": name}),
    )
    invalidate_all_cached()
    try:
        yield
    finally:
        await shop.db.execute("DELETE FROM meta.record_rule WHERE module = 'print-links-test'")
        invalidate_all_cached()


#: Print contacts as the seller; returns the file and how to ask for it again.
type Printed = Callable[[Shop, list[str]], Awaitable[tuple[bytes, Callable[[int], Any]]]]


async def _single(shop: Shop, ids: list[str]) -> tuple[bytes, Callable[[int], Any]]:
    job = await shop.call(
        shop.seller,
        "POST",
        f"{API}/formats/{await _format(shop)}/render",
        status=202,
        json={"entity": CONTACT, "document_id": ids[0]},
    )
    await work(shop.tenant_id, job["job_id"])
    file = await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"])))
    return file, lambda status: shop.job(shop.seller, job["job_id"], status=status)


async def _batch(
    shop: Shop, ids: list[str], mode: str = "combined"
) -> tuple[bytes, Callable[[int], Any]]:
    await _format(shop)
    body = {"entity": CONTACT, "document_ids": ids, "mode": mode}
    batch = await shop.call(shop.seller, "POST", f"{API}/batches/render", status=202, json=body)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    key = batch_zip_key if mode == "zip" else batch_pdf_key
    file = await shop.printed(key(shop.tenant_id, UUID(batch["batch_id"])))
    if mode == "zip":
        with zipfile.ZipFile(io.BytesIO(file)) as archive:
            file = b"".join(archive.read(name) for name in archive.namelist())
    return file, lambda status: shop.batch(shop.seller, batch["batch_id"], status=status)


async def _zip(shop: Shop, ids: list[str]) -> tuple[bytes, Callable[[int], Any]]:
    return await _batch(shop, ids, "zip")


async def _list(shop: Shop, _ids: list[str]) -> tuple[bytes, Callable[[int], Any]]:
    body = {"entity": CONTACT, "columns": ["contact_name", "customer", "phone"]}
    batch = await shop.call(shop.seller, "POST", f"{API}/lists/render", status=202, json=body)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    file = await shop.printed(batch_pdf_key(shop.tenant_id, UUID(batch["batch_id"])))
    return file, lambda status: shop.batch(shop.seller, batch["batch_id"], status=status)


EVERY_WAY: Final = pytest.mark.parametrize("print_as", [_single, _batch, _zip, _list])


@EVERY_WAY
async def test_a_print_names_the_linked_record(shop: Shop, print_as: Printed) -> None:
    customer = await shop.customer("Acme")
    contact = await _contact(shop, "Ada", customer)
    file, _ask = await print_as(shop, [contact["id"]])
    assert b"Acme" in file
    assert customer["id"].encode() not in file
    assert b"None" not in file  # Ada has no phone


@EVERY_WAY
async def test_a_reader_without_the_right_gets_neither_title_nor_id(
    shop: Shop, print_as: Printed
) -> None:
    customer = await shop.customer("Acme")
    contact = await _contact(shop, "Ada", customer)
    async with without_right(shop.db, "can_read"):
        file, ask = await print_as(shop, [contact["id"]])
        assert (await ask(200))["download_url"]
    assert b"Ada" in file
    assert b"Acme" not in file
    assert customer["id"].encode() not in file


@EVERY_WAY
async def test_a_record_rule_hides_a_title(shop: Shop, print_as: Printed) -> None:
    ids = [
        (await _contact(shop, person, await shop.customer(name)))["id"]
        for person, name in (("Ada", "Acme"), ("Bob", "Hidden"))
    ]
    async with _only_customers_called(shop, "Acme"):
        file, ask = await print_as(shop, ids)
        assert b"Acme" in file
        assert b"Hidden" not in file
        assert (await ask(200))["download_url"]


@EVERY_WAY
async def test_a_file_goes_with_the_right_to_read_what_it_names(
    shop: Shop, print_as: Printed
) -> None:
    contact = await _contact(shop, "Ada", await shop.customer("Acme"))
    _file, ask = await print_as(shop, [contact["id"]])
    assert (await ask(200))["download_url"]
    async with without_right(shop.db, "can_read"):
        await ask(404)
    async with _only_customers_called(shop, "Somebody else"):
        await ask(404)
    assert (await ask(200))["download_url"]


@EVERY_WAY
async def test_a_file_follows_what_it_names_not_what_is_linked_now(
    shop: Shop, print_as: Printed
) -> None:
    """The contact moves on to another customer; the file still names the first."""
    acme, beta = await shop.customer("Acme"), await shop.customer("Beta")
    contact = await _contact(shop, "Ada", acme)
    file, ask = await print_as(shop, [contact["id"]])
    assert b"Acme" in file
    path = f"/api/v1/resource/{CONTACT}/{contact['id']}"
    change = {"customer": beta["id"], "version": contact["version"]}
    await shop.call(shop.admin, "PATCH", path, status=200, json=change)
    assert (await ask(200))["download_url"]
    async with _only_customers_called(shop, "Beta"):
        await ask(404)
    async with _only_customers_called(shop, "Acme"):
        assert (await ask(200))["download_url"]


@EVERY_WAY
async def test_a_new_right_takes_no_file_away(shop: Shop, print_as: Printed) -> None:
    ids = [
        (await _contact(shop, person, await shop.customer(name)))["id"]
        for person, name in (("Ada", "Acme"), ("Bob", "Beta"))
    ]
    async with _only_customers_called(shop, "Acme"):
        _file, ask = await print_as(shop, ids)
    assert (await ask(200))["download_url"]


@EVERY_WAY
async def test_a_file_goes_with_the_field_its_titles_come_from(
    shop: Shop, print_as: Printed
) -> None:
    contact = await _contact(shop, "Ada", await shop.customer("Acme"))
    other = await _contact(shop, "Bob", await shop.customer("Beta"))
    _file, ask = await print_as(shop, [contact["id"]])
    async with restricted_field(shop.db, "customer_name"):
        await ask(404)
        # Printed now, it has the number of the customer, and may be fetched.
        file, ask_other = await print_as(shop, [other["id"]])
        assert b"Beta" not in file
        assert (await ask_other(200))["download_url"]
    assert (await ask(200))["download_url"]


async def test_no_title_is_recorded(shop: Shop) -> None:
    """The input is deleted with the print; the rest of the rows stay for good."""
    contact = await _contact(shop, "Ada", await shop.customer("Acme"))
    await _single(shop, [contact["id"]])
    await _batch(shop, [contact["id"]])
    kept = await shop.everything_stored(
        ["printing.print_input", "printing.print_job", "printing.print_batch", "printing.print_log"]
    )
    assert "Acme" not in kept


async def test_a_new_name_makes_a_new_file_and_keeps_the_old_one(shop: Shop) -> None:
    """The document itself did not change, so it alone would mean the finished file."""
    customer = await shop.customer("Acme")
    contact = await _contact(shop, "Ada", customer)
    path = f"{API}/formats/{await _format(shop)}/render"

    async def ask() -> str:
        body = {"entity": CONTACT, "document_id": contact["id"]}
        job = await shop.call(shop.seller, "POST", path, status=202, json=body)
        return str(job["job_id"])

    first = await ask()
    await work(shop.tenant_id, first)
    assert await ask() == first
    await shop.call(
        shop.admin,
        "PATCH",
        f"/api/v1/resource/{CUSTOMER}/{customer['id']}",
        status=200,
        json={"customer_name": "Renamed", "version": customer["version"]},
    )
    second = await ask()
    assert second != first
    await work(shop.tenant_id, second)
    assert b"Renamed" in await shop.printed(pdf_key(shop.tenant_id, UUID(second)))
    assert (await shop.job(shop.seller, first))["download_url"]


async def test_a_preview_and_a_sample_name_linked_records(shop: Shop) -> None:
    contact = await _contact(shop, "Ada", await shop.customer("Acme"))
    path = f"{API}/formats/{await _format(shop)}/preview"
    for body, expected in (
        ({"document_id": contact["id"]}, "Ada works for Acme."),
        ({"sample": True}, "Sample contact name works for Sample customer."),
    ):
        shown = await shop.call(
            shop.admin, "POST", path, status=200, json={"entity": CONTACT, **body}
        )
        assert expected in shown["html"]


async def _saved_as(link: str) -> str:
    async with httpx.AsyncClient() as client:
        answer = await client.get(link)
    assert answer.status_code == 200
    kind, _, name = answer.headers["content-disposition"].partition("; filename*=UTF-8''")
    assert kind == "attachment"
    return unquote(name)


async def test_a_file_is_saved_under_the_name_of_its_document(shop: Shop) -> None:
    await shop.db.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", shop.tenant_id
    )
    customer = await shop.customer("Acme")
    people = [await _contact(shop, name, customer) for name in ("Ada", "Bob")]
    ids = [person["id"] for person in people]
    first = f"Kapcsolattartó {people[0]['name']}"
    for print_as, chosen, expected in (
        (_single, ids[:1], f"{first}.pdf"),
        (_batch, ids[:1], f"{first}.pdf"),
        (_batch, ids, "Kapcsolattartó - 2 dokumentum.pdf"),
        (_zip, ids, "Kapcsolattartó - 2 dokumentum.zip"),
        (_list, ids, "Kapcsolattartó lista.pdf"),
    ):
        _file, ask = await print_as(shop, chosen)
        assert await _saved_as((await ask(200))["download_url"]) == expected
