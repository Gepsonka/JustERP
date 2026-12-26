"""A document looks the same in a batch as in a print of its own (issue #477)."""

from __future__ import annotations

import io
import zipfile
from uuid import UUID

import pytest
from erp_printing.files import batch_pdf_key, batch_zip_key, pdf_key
from printing_helpers import Shop, work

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
    ids = [(await shop.customer(name))["id"] for name in ("Alma", "Barack", "Citrom")]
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
    assert [name[:5] for name in names] == ["0001-", "0002-", "0003-"]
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
