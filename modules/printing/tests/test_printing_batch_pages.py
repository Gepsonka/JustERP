"""A document looks the same in a batch as in a print of its own (issue #477)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from erp_printing import access, documents, jobs, service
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


async def test_a_combined_pdf_has_the_pages_of_the_single_prints(shop: Shop) -> None:
    """Each document with its own header and footer: it goes to its own customer."""
    await _dressed_format(shop)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack")]
    pdf = (await _batch_pdf(shop, ids)).replace(b") Tj T* (", b"")
    for name in (b"Alma", b"Barack"):
        for text in (b"Header %s", b"First header %s", b"%s owes"):
            assert pdf.count(text % name) == 1
    assert pdf.count(b"Footer 0,50") == 2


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
        assert alike.count(b"DRAFT") == 3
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


def _pages_of(size: int, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Have batches read ``size`` documents a page; returns what they read, as it grows."""
    read: list[dict[str, Any]] = []
    really_read = documents.read_documents

    async def _in_pages(
        engine: Any, entity: str, ids: Sequence[UUID], **more: Any
    ) -> AsyncIterator[list[dict[str, Any]]]:
        for start in range(0, len(ids), size):
            async for page in really_read(engine, entity, ids[start : start + size], **more):
                read.extend(page)
                yield page

    monkeypatch.setattr(documents, "read_documents", _in_pages)
    return read


async def test_a_batch_stops_reading_at_the_first_page_too_many(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documents are read a page at a time, here one, so a refusal comes before the rest."""
    made = await shop.format(is_default=True)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack", "Citrom")]
    read = _pages_of(1, monkeypatch)
    await shop.render_batch(shop.admin, ids[:1])
    size = len(json.dumps(read[0], default=str))
    batch = {"entity": CUSTOMER, "document_ids": ids}
    for limit, value, reads, message in (
        ("MAX_SNAPSHOT_BYTES", size // 2, 1, "has too many lines"),
        ("MAX_REQUEST_BYTES", size + size // 2, 2, "Print them in parts"),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(service, limit, value)
            read.clear()
            refused = await shop.call(
                shop.admin, "POST", f"{API}/batches/render", status=400, json=batch
            )
            assert message in refused["detail"]
            assert len(read) == reads
            if limit == "MAX_SNAPSHOT_BYTES":
                refused = await shop.print(shop.admin, made["id"], ids[0], status=400)
                assert message in refused["detail"]
    assert await shop.waiting_input() == 1


async def test_a_batch_in_several_pages_keeps_the_order(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shop.format(is_default=True)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack", "Citrom")]
    _pages_of(2, monkeypatch)
    monkeypatch.setattr(access, "PAGE", 2)
    batch = await shop.render_batch(shop.seller, ids[::-1])
    kept = await shop.db.fetchval(
        "SELECT content FROM printing.print_input WHERE tenant_id = $1", shop.tenant_id
    )
    assert [row["id"] for row in json.loads(kept)["rows"]] == ids[::-1]
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    await shop.batch(shop.seller, batch["batch_id"])
    # The last page counts as well.
    await shop.db.execute("DELETE FROM crm.customer WHERE id = $1", UUID(ids[0]))
    await shop.batch(shop.seller, batch["batch_id"], status=404)


async def test_the_language_of_the_company_is_looked_up_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shop.format(is_default=True)
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack", "Citrom")]
    asked: list[Any] = []
    really = jobs.resolve_print_language

    async def _counted(connection: Any, *, tenant_id: UUID, document: Any) -> str | None:
        asked.append(document["id"])
        return await really(connection, tenant_id=tenant_id, document=document)

    monkeypatch.setattr(jobs, "resolve_print_language", _counted)
    batch = await shop.render_batch(shop.admin, ids)
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    assert (await shop.batch(shop.admin, batch["batch_id"]))["status"] == "done"
    assert asked == ids[:1]


async def test_a_record_selected_twice_prints_once(shop: Shop) -> None:
    await shop.format(is_default=True)
    first, second = [(await shop.customer(name))["id"] for name in ("Alma", "Barack")]
    batch = await shop.render_batch(shop.admin, [second, first, second])
    assert batch["total"] == 2
