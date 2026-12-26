"""A document looks the same in a batch as in a print of its own (issue #477)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import pytest
from erp_printing.files import batch_pdf_key, batch_zip_key, pdf_key
from printing_helpers import API, CUSTOMER, Shop, work

pytestmark = pytest.mark.db


async def _dressed_format(shop: Shop) -> str:
    """A format with every part, for a tenant that prints in Hungarian."""
    await shop.db.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", shop.tenant_id
    )
    made = await shop.format(
        template="{{ doc.customer_name }} owes {{ 1234.5|format_number }}",
        header_html="Header {{ doc.customer_name }}",
        footer_html="Footer {{ 0.5|format_number }}",
        header_first_page_html="First header {{ doc.customer_name }}",
        footer_first_page_html="First footer {{ tenant.name }}",
        is_default=True,
    )
    return str(made["id"])


async def test_a_zip_holds_what_single_prints_make(shop: Shop) -> None:
    format_id = await _dressed_format(shop)
    customers = [await shop.customer(name) for name in ("Alma", "Barack", "Citrom")]
    ids, numbers = ([made[key] for made in customers] for key in ("id", "name"))
    single = []
    for document_id in ids:
        job = await shop.print(shop.admin, format_id, document_id)
        await work(shop.tenant_id, job["job_id"])
        single.append(await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"]))))
    batch = await shop.render_batch(shop.admin, ids, mode="zip")
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    stored = await shop.printed(batch_zip_key(shop.tenant_id, UUID(batch["batch_id"])))
    with zipfile.ZipFile(io.BytesIO(stored)) as archive:
        names = archive.namelist()
        assert [archive.read(name) for name in names] == single
    # The names of the records, without a double.
    assert names == [f"Ügyfél {name}.pdf" for name in numbers]
    # And that is not because both lack something.
    for text in (b"Header Barack", b"Footer 0,50", b"First header Barack", b"First footer"):
        assert text in single[1]


async def test_a_combined_pdf_has_the_header_of_its_first_document(shop: Shop) -> None:
    await _dressed_format(shop)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack")]
    batch = await shop.render_batch(shop.admin, ids)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    pdf = await shop.printed(batch_pdf_key(shop.tenant_id, UUID(batch["batch_id"])))
    pdf = pdf.replace(b") Tj T* (", b"")  # the test double breaks lines inside a word
    for text in (
        b"Header Alma",
        b"First header Alma",
        b"Footer 0,50",
        b"Alma owes",
        b"Barack owes",
    ):
        assert text in pdf
    assert b"Header Barack" not in pdf


@asynccontextmanager
async def _submittable_customers(shop: Shop) -> AsyncIterator[None]:
    """Customers as a document that has drafts, for as long as the test runs."""
    change = "UPDATE meta.entity SET is_submittable = $1 WHERE key = $2"
    await shop.db.execute(change, True, CUSTOMER)
    try:
        yield
    finally:
        await shop.db.execute(change, False, CUSTOMER)


async def _batch_pdf(shop: Shop, ids: list[str]) -> bytes:
    batch = await shop.render_batch(shop.admin, ids)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    return await shop.printed(batch_pdf_key(shop.tenant_id, UUID(batch["batch_id"])))


async def test_only_a_document_that_can_be_submitted_is_a_draft(shop: Shop) -> None:
    made = await shop.format(is_default=True)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack")]
    job = await shop.print(shop.admin, made["id"], ids[0])
    await work(shop.tenant_id, job["job_id"])
    assert b"DRAFT" not in await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"])))
    body = {"entity": CUSTOMER, "document_id": ids[0]}
    preview = f"{API}/formats/{made['id']}/preview"
    page = await shop.call(shop.admin, "POST", preview, status=200, json=body)
    assert "DRAFT" not in page["html"]
    assert b"DRAFT" not in await _batch_pdf(shop, ids)

    async with _submittable_customers(shop):
        page = await shop.call(shop.admin, "POST", preview, status=200, json=body)
        assert ">DRAFT<" in page["html"]
        job = await shop.print(shop.admin, made["id"], ids[1])
        await work(shop.tenant_id, job["job_id"])
        assert b"DRAFT" in await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"])))


async def test_a_combined_pdf_marks_only_the_documents_it_is_true_for(shop: Shop) -> None:
    """A valid document next to a cancelled one must not look cancelled."""
    await shop.format(is_default=True)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack", "Citrom")]
    async with _submittable_customers(shop):
        alike = (await _batch_pdf(shop, ids)).replace(b") Tj T* (", b"")
        # One for all: the watermark of the page itself.
        assert alike.count(b"DRAFT") == 1
        async with shop.db.transaction():
            await shop.db.execute("SET LOCAL session_replication_role = 'replica'")
            for document_id, status in zip(ids, (1, 2, 0), strict=True):
                await shop.db.execute(
                    "UPDATE crm.customer SET docstatus = $1, version = version + 1 WHERE id = $2",
                    status,
                    UUID(document_id),
                )
        mixed = (await _batch_pdf(shop, ids)).replace(b") Tj T* (", b"")
    marks = [mixed.index(text) for text in (b"Alma", b"CANCELLED", b"Barack", b"DRAFT", b"Citrom")]
    assert marks == sorted(marks)
    assert mixed.count(b"CANCELLED") == mixed.count(b"DRAFT") == 1
