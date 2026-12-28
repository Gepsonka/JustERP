"""The shipped documents on paper, made by the real typesetter (issue #526)."""

from __future__ import annotations

import io
import re
from typing import Any, Final
from uuid import UUID

import pytest
from erp_printing.fixtures import DOCUMENT_FOOTER
from erp_printing.layout import DOCUMENT_CSS, document_template
from erp_printing.rendering import render_pdfs
from erp_printing.service import (
    build_template_context,
    page_options_from_format,
    render_format_page,
)
from printing_helpers import CALLER, needs_weasyprint
from pypdf import PdfReader
from test_layout import SALES_INVOICE, SHIPPED

pytestmark = needs_weasyprint

#: One document with the fields of all of them.
DOCUMENT: Final[dict[str, Any]] = {
    "name": "DOC-2026-00001",
    "docstatus": 1,
    "customer": "Kovács és Társa Kft.",
    "supplier": "Kovács és Társa Kft.",
    "party": "Kovács és Társa Kft.",
    "company_name": "Árvíztűrő Tükörfúrógépgyártó, Forgalmazó és Szolgáltató Működő Nyrt.",
    "company_address_line1": "Bajcsy-Zsilinszky Endre út 123-125.",
    "company_postal_code": "1011",
    "company_city": "Budapest",
    "company_country": "HU",
    "company_tax_id": "12345676-2-41",
    "company_bank_iban": "HU42 1177 3016 1111 1018 0000 0000",
    "party_address_line1": "Nagyszombati Kossuth Lajos utca 9.",
    "party_city": "Hódmezővásárhely",
    "delivery_date": "2026-12-20",
    "posting_date": "2026-12-27",
    "order_date": "2026-12-27",
    "valid_until": "2026-12-27",
    "currency_code": "EUR",
    "subtotal": "1234.56",
    "tax_total": "333.33",
    "grand_total": "1567.89",
    "amount": "1567.89",
    "tax_breakdown": [
        {"tax_code": "simple-27", "rate": "27", "taxable_base": "1234.56", "tax_amount": "333.33"}
        | {"tax_category": "standard", "reverse_charge": False, "exemption_reason": None}
    ],
}
LONG: Final = 90


def _document(rows: int, **more: Any) -> dict[str, Any]:
    lines = [
        {
            "item": f"Árvíztűrő tükörfúrógép, {number}. sor, with a name that takes two lines",
            "qty": "1.5",
            "uom": "pcs",
            "rate": "12.50",
            "amount": "18.75",
            "tax_rate": "27",
            "invoice_name": f"SINV-{number:05}",
            "allocated_amount": "18.75",
        }
        for number in range(1, rows + 1)
    ]
    return {**DOCUMENT, "lines": lines, "allocations": lines, **more}


async def _printed(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    language: str | None,
    *documents: dict[str, Any],
    joined: bool = False,
) -> list[list[str]]:
    """For each PDF, one for a document or one of all, the text of every page."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    shipped = SHIPPED[key]
    format_row = {
        "title": shipped["title"],
        "template": document_template(shipped["layout"]),
        "footer_html": DOCUMENT_FOOTER,
    }
    html = []
    for document in documents:
        # Whatever a layout prints as a link is its own title here.
        texts = [*document.values(), *(row["item"] for row in document["lines"])]
        context = build_template_context(
            document,
            format_title=shipped["title"],
            entity_key=shipped["entity_key"],
            template_version=1,
            tenant_id=UUID(int=1),
            tenant_name="Seller Ltd",
            language=language,
            titles={text: text for text in texts if isinstance(text, str)},
            submittable=True,
        )
        html.append(await render_format_page(format_row, context, caller=CALLER))
    options = page_options_from_format(format_row)
    pdfs = await render_pdfs(html, options, seconds=120, caller=CALLER, joined=joined)
    return [
        [re.sub(r"\s+", " ", page.extract_text()) for page in PdfReader(io.BytesIO(pdf)).pages]
        for pdf in pdfs
    ]


TEXTS: Final = {
    None: ("Page {} of {}", "Printed: ", "has been cancelled", "CANCELLED"),
    "hu": ("{}. oldal, összesen {}", "Nyomtatva: ", "törölték", "TÖRÖLVE"),
}


@pytest.mark.parametrize("language", [None, "hu"])
@pytest.mark.parametrize("key", SHIPPED)
async def test_short_long_and_cancelled(
    monkeypatch: pytest.MonkeyPatch, key: str, language: str | None
) -> None:
    number, printed_at, notice, watermark = TEXTS[language]

    [short], pages, [cancelled] = await _printed(
        monkeypatch, key, language, _document(2), _document(LONG), _document(2, docstatus=2)
    )
    assert number.format(1, 1) in short
    assert notice not in short
    assert watermark not in short

    assert len(pages) > 2
    title = "Megnevezés" if language else "Item"
    if key == "payments.payment_entry.receipt":
        title = "Számla" if language else "Invoice"
    for index, page in enumerate(pages, start=1):
        assert number.format(index, len(pages)) in page
        assert "DOC-2026-00001" in page
        assert printed_at in page
        # The head of the table stands above its rows on every page that has some.
        assert title in page or ". sor" not in page
    # Every line is there once and in one piece.
    whole = " ".join(pages)
    for row in range(1, LONG + 1):
        line = f" {row}. sor, with a name that takes two lines"
        if key == "payments.payment_entry.receipt":
            line = f"SINV-{row:05}"
        assert sum(line in page for page in pages) == 1, line
        assert whole.count(line) == 1
    # The totals and the taxes they come from are not torn apart.
    if "totals" in SHIPPED[key]["layout"]:
        [last] = [page for page in pages if re.search(r"1.567[.,]89", page)]
        assert "taxes" not in SHIPPED[key]["layout"] or re.search(r"1.234[.,]56.*333[.,]33", last)

    assert notice in cancelled
    assert watermark in cancelled.replace(" ", "")


async def test_the_totals_stay_with_their_taxes_wherever_the_page_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One more line each time, so that the page ends at every place of the totals."""
    invoices = [_document(rows) for rows in range(8, 34)]
    for pages in await _printed(monkeypatch, SALES_INVOICE, None, *invoices):
        [last] = [page for page in pages if "1,567.89" in page]
        assert re.search(r"Taxable amount.*1,234\.56.*333\.33.*1,567\.89", last), len(pages)


async def test_a_short_unit_is_not_broken_and_a_long_one_does_not_push_out_the_amounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "Árvíztűrő tükörfúrógép kiegészítő alkatrészkészlettel, hosszú megnevezéssel"
    row = {"item": name, "qty": "1", "rate": "1234.56", "amount": "9876543.21", "tax_rate": "27"}
    row |= {"discount_percent": "12.5", "applied_tax_rate": "27", "reverse_charge": True}
    more = {"discount_total": "1", "company_email": "x" * 40 + "@example.com"}
    [[page]] = await _printed(
        monkeypatch,
        SALES_INVOICE,
        "hu",
        {**DOCUMENT, **more, "lines": [{**row, "uom": "négyzetméter"}, {**row, "uom": "W" * 50}]},
    )
    assert " négyzetméter " in page
    assert page.count("W") == 50
    assert "W" * 50 not in page
    assert page.count("9 876 543,21 EUR") == 2
    # Words beside the amounts give way before the name of the item does.
    assert "alkatrészkészlettel," in page


def _untimed(pages: list[str]) -> list[str]:
    """The pages without their print time: a minute may pass between two prints."""
    timed = [re.subn(r"Printed: .*? UTC", "Printed", page) for page in pages]
    assert all(count == 1 for _, count in timed)
    return [page for page, _ in timed]


async def test_a_joined_pdf_has_the_pages_of_the_single_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every page of a draft and of a cancelled invoice is marked, no page of a valid one.

    And each invoice counts its own pages: they go to different customers.
    """
    documents = [_document(60, docstatus=0), _document(60), _document(60, docstatus=2)]
    alone = await _printed(monkeypatch, SALES_INVOICE, None, *documents)
    [joined] = await _printed(monkeypatch, SALES_INVOICE, None, *documents, joined=True)
    draft, valid, cancelled = alone
    assert _untimed(joined) == _untimed([*draft, *valid, *cancelled])
    assert len(draft) == len(valid) == len(cancelled) > 1
    for pages, mark in ((draft, "DRAFT"), (cancelled, "CANCELLED")):
        for number, page in enumerate(pages, start=1):
            assert mark in page.replace(" ", "")
            assert f"Page {number} of {len(pages)}" in page
    assert not any("DRAFT" in text or "CANCELLED" in text for text in valid)


@needs_weasyprint
def test_the_notice_stands_clear_of_the_letterhead() -> None:
    from weasyprint import HTML

    body = '<div class="print-document"><p class="print-notice">Draft</p></div>'
    [page] = HTML(string=f"<style>{DOCUMENT_CSS}</style>{body}").render().pages
    [notice] = [box for box in page._page_box.descendants() if box.element_tag == "p"][:1]
    assert notice.margin_top > 10


async def test_an_invoice_of_a_thousand_lines_prints(monkeypatch: pytest.MonkeyPatch) -> None:
    invoice = _document(1000)
    [pages] = await _printed(monkeypatch, SALES_INVOICE, None, invoice)
    assert "1,567.89" in pages[-1]
    assert sum(page.count(". sor, with a name") for page in pages) == 1000
