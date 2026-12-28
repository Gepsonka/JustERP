"""Printed invoices show what is stored, to whom may see it (issue #526).

The pages come from the printing API, so everything between the database and the
paper takes part. Without printing, invoicing ships nothing and works as before.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from decimal import Decimal
from html import unescape
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.registries import build_engine_registries
from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
from erp_core.testing import clear_module_enabled_cache
from erp_invoicing import module as invoicing_module
from erp_invoicing.fixtures import DEFAULT_FORMATS, ensure_default_formats
from erp_invoicing.kinds import PURCHASE_INVOICE, SALES_INVOICE
from erp_printing import module as printing_module
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

FORMATS = "/api/v1/m/printing/formats"
#: Three rates, one of them 0 %, a discount and a price of a tenth of a cent.
LINES = [
    {"item": "Desk", "qty": "3", "rate": "349.90", "discount_percent": "12.5", "tax_rate": "27"},
    {"item": "Screw", "qty": "1500", "rate": "0.0035", "tax_rate": "5"},
    {"item": "Book", "qty": "1.5", "rate": "11.99", "tax_rate": "0"},
]


async def _forget_formats(tenant_id: UUID) -> None:
    admin = await connect_admin()
    try:
        await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
    finally:
        await admin.close()


@pytest_asyncio.fixture
async def services() -> AsyncIterator[None]:
    """The services of all modules, registered as at startup."""
    before = get_service_registry()
    await build_engine_registries()
    try:
        yield
    finally:
        set_service_registry(before)


async def _enable(tenant_id: UUID, *modules: str) -> None:
    admin = await connect_admin()
    try:
        await admin.executemany(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, $2, 'enabled') ON CONFLICT DO NOTHING",
            [(tenant_id, module) for module in modules],
        )
    finally:
        await admin.close()
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


@pytest_asyncio.fixture
async def printing_tenant(
    invoicing_tenants: dict[str, Any], services: None
) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with printing and the formats invoicing ships."""
    _ = services
    tenant_id = invoicing_tenants["tenant_id"]
    await _enable(tenant_id, "printing")
    admin = await connect_admin()
    try:
        await ensure_default_formats(TenantConnection(admin, tenant_id), tenant_id=tenant_id)
        yield invoicing_tenants
    finally:
        await admin.close()
        await _forget_formats(tenant_id)


async def _page(app: Any, entity: str, document_id: str) -> str:
    """The page the shipped format makes for the person signed in to ``app``."""
    about = {"entity": entity, "document_id": document_id}
    offered = await api_request(app, "GET", f"{FORMATS}/choices", params=about)
    assert offered.status_code == 200, offered.text
    [shipped] = offered.json()
    response = await api_request(
        app,
        "POST",
        f"{FORMATS}/{shipped['id']}/preview",
        json={"entity": entity, "document_id": document_id},
    )
    assert response.status_code == 200, response.text
    page: str = response.json()["html"]
    return page[page.index("<body") :]


async def _read(app: Any, entity: str, document_id: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/resource/{entity}/{document_id}")
    assert response.status_code == 200, response.text
    document: dict[str, Any] = response.json()
    return document


def _rows(page: str) -> list[list[str]]:
    """The text of every table cell, row by row."""
    return [
        [
            re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", "", cell))).strip()
            for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, flags=re.DOTALL)
        ]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.DOTALL)
    ]


def _number(text: str, *, decimal: str = ".") -> Decimal:
    """What a person reads: the number without its currency, spaces and grouping."""
    digits = re.sub(rf"[^\d{re.escape(decimal)}]", "", text)
    return Decimal(digits.replace(decimal, "."))


def _total(page: str, label: str, *, decimal: str = ".") -> Decimal:
    [value] = [row[1] for row in _rows(page) if len(row) == 2 and row[0] == label]
    return _number(value, decimal=decimal)


def _assert_printed_as_stored(
    page: str, stored: dict[str, Any], *, labels: list[str], decimal: str = "."
) -> None:
    """Every amount of the page equals the stored one, and no line is missing."""
    rows = _rows(page)
    for line in stored["lines"]:
        [row] = [row for row in rows if row[0] == line["item"]]
        numbers = [_number(cell, decimal=decimal) for cell in row[1:]]
        assert numbers[0] == Decimal(line["qty"])
        assert numbers[1] == Decimal(line["rate"])
        assert numbers[-1] == Decimal(line["amount"])
        if "discount_percent" in line and Decimal(stored["discount_total"]):
            assert numbers[2] == Decimal(line["discount_percent"])
        assert numbers[-2] == Decimal(line["tax_rate"] or 0)
    taxes = [row for row in rows if len(row) == 3 and "%" in row[0]]
    # The lowest rate first, in whatever order they are stored.
    assert [[_number(cell, decimal=decimal) for cell in row] for row in taxes] == sorted(
        [Decimal(tax[name]) for name in ("rate", "taxable_base", "tax_amount")]
        for tax in stored["tax_breakdown"]
    )
    fields = ("subtotal", "tax_total", "grand_total")
    for label, field in zip(labels, fields, strict=True):
        assert _total(page, label, decimal=decimal) == Decimal(stored[field]), field


async def test_a_sales_invoice_prints_its_stored_amounts(printing_tenant: dict[str, Any]) -> None:
    """Several rates, a 0 % line and a discount; first as a draft, then submitted."""
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    draft = await seed_invoice(
        app,
        SALES_INVOICE,
        lines=LINES,
        due_date="2026-03-10",
        tax_number="12345678-2-42",
        remarks="Thank you",
    )
    labels = ["Subtotal", "Tax", "Total"]
    page = await _page(app, SALES_INVOICE, draft["id"])
    stored = await _read(app, SALES_INVOICE, draft["id"])
    assert len(stored["tax_breakdown"]) == 3
    _assert_printed_as_stored(page, stored, labels=labels)
    assert _total(page, "Discount") == Decimal(stored["discount_total"]) > 0
    assert ">DRAFT<" in page
    assert "Still due" not in page
    for text in ("Invoice", stored["name"], "ACME", "12345678-2-42", "2026-03-10", "Thank you"):
        assert text in page
    # One currency: there is no rate to tell.
    assert "Exchange rate" not in page

    assert (await submit_doc(app, SALES_INVOICE, stored)).status_code == 200
    page = await _page(app, SALES_INVOICE, draft["id"])
    stored = await _read(app, SALES_INVOICE, draft["id"])
    _assert_printed_as_stored(page, stored, labels=labels)
    assert _total(page, "Still due") == Decimal(stored["grand_total"])
    assert "DRAFT" not in page
    assert "cancelled" not in page

    assert (await cancel_doc(app, SALES_INVOICE, stored)).status_code == 200
    page = await _page(app, SALES_INVOICE, draft["id"])
    _assert_printed_as_stored(page, stored, labels=labels)
    assert ">CANCELLED<" in page
    assert "This document has been cancelled" in page
    assert "Still due" not in page


async def test_a_foreign_invoice_in_hungarian(printing_tenant: dict[str, Any]) -> None:
    """Texts, dates and amounts in the language of the tenant, with the exchange rate."""
    await _speak(printing_tenant["tenant_id"], "hu")
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    lines = [{**line, "rate": str(Decimal(line["rate"]) * 1000)} for line in LINES]
    invoice = await seed_invoice(
        app, SALES_INVOICE, lines=lines, currency_code="EUR", exchange_rate="1.0835"
    )
    page = await _page(app, SALES_INVOICE, invoice["id"])
    stored = await _read(app, SALES_INVOICE, invoice["id"])
    assert Decimal(stored["grand_total"]) > 1_000_000
    _assert_printed_as_stored(page, stored, labels=["Részösszeg", "Adó", "Végösszeg"], decimal=",")
    rows = _rows(page)
    assert ["Kiállítás dátuma", "2026. febr. 10."] in rows
    assert ["Árfolyam", f"1 EUR = 1,0835 {stored['base_currency']}"] in rows
    assert ">PISZKOZAT<" in page
    [total] = [row[1] for row in rows if row[0] == "Végösszeg"]
    assert total.endswith("EUR")


async def test_a_currency_with_three_decimals(
    fx_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    app = app_for(fx_tenant["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(
        app,
        SALES_INVOICE,
        lines=[{"item": "Tea", "qty": "1", "rate": "1.235", "tax_rate": "5"}],
        currency_code="KWD",
    )
    page = await _page(app, SALES_INVOICE, invoice["id"])
    _assert_printed_as_stored(
        page, await _read(app, SALES_INVOICE, invoice["id"]), labels=["Subtotal", "Tax", "Total"]
    )
    assert "KWD 1.235" in page


async def test_a_part_payment_changes_what_is_due(printing_tenant: dict[str, Any]) -> None:
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(app, SALES_INVOICE, lines=LINES)
    assert (await submit_doc(app, SALES_INVOICE, invoice)).status_code == 200
    admin = await connect_admin()
    try:
        # What payments does through invoicing's service.
        await admin.execute(
            "UPDATE invoicing.sales_invoice SET outstanding_amount = 100.01,"
            " status = 'Partially Paid' WHERE id = $1",
            UUID(invoice["id"]),
        )
    finally:
        await admin.close()
    page = await _page(app, SALES_INVOICE, invoice["id"])
    stored = await _read(app, SALES_INVOICE, invoice["id"])
    assert _total(page, "Still due") == Decimal(stored["outstanding_amount"]) == Decimal("100.01")
    assert _total(page, "Total") == Decimal(stored["grand_total"])


async def test_a_country_pack_gives_the_reason_for_zero(
    hu_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    """Rates that come from tax categories, one of them exempt."""
    app = app_for(hu_tenant["users"]["admin"], ("Tenant Admin",))
    settings = "/api/v1/settings/core.TaxSettings"
    version = (await api_request(app, "GET", settings)).json()["version"]
    chosen = await api_request(app, "PATCH", settings, json={"version": version, "provider": "hu"})
    assert chosen.status_code == 200, chosen.text
    invoice = await seed_invoice(
        app,
        SALES_INVOICE,
        lines=[
            {"item": "Desk", "qty": "1", "rate": "1000", "tax_rate": None},
            {
                "item": "Lesson",
                "qty": "1",
                "rate": "500",
                "tax_category": "exempt",
                "tax_rate": None,
            },
        ],
        tax_country="HU",
        party_country="HU",
    )
    page = await _page(app, SALES_INVOICE, invoice["id"])
    stored = await _read(app, SALES_INVOICE, invoice["id"])
    reasons = [tax["exemption_reason"] for tax in stored["tax_breakdown"]]
    [reason] = [reason for reason in reasons if reason]
    rows = _rows(page)
    [exempt] = [row for row in rows if row[0] == f"0% \u2013 {reason}"]
    assert [_number(cell) for cell in exempt[1:]] == [500, 0]
    [lesson] = [row for row in rows if row[0] == "Lesson"]
    assert lesson[-2] == "0%"
    # Neither a rate nor a category of its own: the default of the country.
    [desk] = [row for row in rows if row[0] == "Desk"]
    assert desk[-2] == "27%"
    assert [Decimal(line["applied_tax_rate"]) for line in stored["lines"]] == [27, 0]
    assert _total(page, "Tax") == Decimal(stored["tax_total"]) == 270


async def test_the_reason_is_in_the_language_of_the_invoice_and_stays_as_issued(
    hu_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    app = app_for(hu_tenant["users"]["admin"], ("Tenant Admin",))
    settings = "/api/v1/settings/core.TaxSettings"
    version = (await api_request(app, "GET", settings)).json()["version"]
    chosen = await api_request(app, "PATCH", settings, json={"version": version, "provider": "hu"})
    assert chosen.status_code == 200, chosen.text
    line = {"qty": "1", "rate": "500", "tax_rate": None}
    lines = [
        {"item": "Work", "tax_category": "exempt", **line},
        {"item": "Lesson", "tax_category": "exempt_activity", **line},
        {"item": "Scrap", "tax_category": "reverse_charge", **line},
    ]

    async def issued() -> dict[str, Any]:
        draft = await seed_invoice(
            app, SALES_INVOICE, lines=lines, tax_country="HU", party_country="HU"
        )
        return await _submitted(app, SALES_INVOICE, draft)

    english = [
        "0% \u2013 Small business VAT exemption (AAM)",
        "0% \u2013 VAT-exempt activity (TAM)",
        "Reverse charge",
    ]
    hungarian = [
        "0% \u2013 Alanyi adómentes (AAM)",
        "0% \u2013 Tárgyi adómentes (TAM)",
        "Fordított adózás",
    ]

    async def reasons(invoice: dict[str, Any]) -> list[str]:
        rows = _rows(await _page(app, SALES_INVOICE, invoice["id"]))
        first = [row[0] for row in rows if len(row) == 3]
        return first[1:]  # without the heading

    old = await issued()
    assert await reasons(old) == english
    await _speak(hu_tenant["tenant_id"], "hu")
    assert await reasons(await issued()) == hungarian
    # What was issued in English keeps its reasons, whatever is spoken now.
    assert [row.partition(" \u2013 ")[2] for row in (await reasons(old))[:2]] == [
        row.partition(" \u2013 ")[2] for row in english[:2]
    ]
    assert (await reasons(old))[2].endswith("Reverse charge")


async def test_a_reverse_charge_is_not_printed_as_a_rate(
    hu_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    """Bought in another EU country: by default the buyer accounts for the tax."""
    app = app_for(hu_tenant["users"]["admin"], ("Tenant Admin",))
    settings = "/api/v1/settings/core.TaxSettings"
    version = (await api_request(app, "GET", settings)).json()["version"]
    chosen = await api_request(app, "PATCH", settings, json={"version": version, "provider": "hu"})
    assert chosen.status_code == 200, chosen.text
    line = {"qty": "1", "rate": "100", "tax_rate": None}
    invoice = await seed_invoice(
        app,
        PURCHASE_INVOICE,
        lines=[{"item": "Chair", **line}, {"item": "Fee", "tax_category": "standard", **line}],
        tax_country="HU",
        party_country="DE",
        tax_number="DE123456789",
    )
    stored = await _read(app, PURCHASE_INVOICE, invoice["id"])
    assert [Decimal(row["applied_tax_rate"]) for row in stored["lines"]] == [27, 27]
    assert [row["reverse_charge"] for row in stored["lines"]] == [True, False]
    page = await _page(app, PURCHASE_INVOICE, invoice["id"])
    rows = {row[0]: row for row in _rows(page)}
    assert rows["Chair"][-2] == "Reverse charge"
    assert rows["Fee"][-2] == "27%"
    taxed = rows["Reverse charge"]
    assert _number(taxed[1]) == 100
    assert taxed[2] == "Reverse charge"
    assert _total(page, "Tax") == Decimal(stored["tax_total"]) == 27


async def test_a_purchase_invoice_is_an_internal_record(printing_tenant: dict[str, Any]) -> None:
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    lines = [{k: v for k, v in line.items() if k != "discount_percent"} for line in LINES]
    invoice = await seed_invoice(app, PURCHASE_INVOICE, lines=lines)
    page = await _page(app, PURCHASE_INVOICE, invoice["id"])
    stored = await _read(app, PURCHASE_INVOICE, invoice["id"])
    _assert_printed_as_stored(page, stored, labels=["Subtotal", "Tax", "Total"])
    assert "Internal record of a supplier" in page
    assert ["Status", "Draft"] in _rows(page)


async def _speak(tenant_id: UUID, language: str) -> None:
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE core.tenant SET default_language = $2 WHERE id = $1", tenant_id, language
        )
    finally:
        await admin.close()


async def _submitted(app: Any, entity: str, draft: dict[str, Any]) -> dict[str, Any]:
    response = await submit_doc(app, entity, draft)
    assert response.status_code == 200, response.text
    invoice: dict[str, Any] = response.json()
    return invoice


def _text(page: str) -> str:
    """What a person reads, without the time of the print."""
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", page)))
    return re.sub(r"Printed: .*? UTC", "", text)


async def test_an_old_invoice_prints_as_it_was_issued(
    sales_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    """Whatever changes later: the company, its bank, the customer or the workspace."""
    tenant_id = printing_tenant["tenant_id"]
    await _enable(tenant_id, "payments")
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    company = await create_doc(
        app,
        "core.Company",
        {"company_name": "Alfa Kft.", "address_line1": "Old Street 1", "tax_id": "OLD-TAX"},
    )
    bank = {
        "account": str(printing_tenant["accounts"]["6500"]),
        "currency_code": "USD",
        "invoice_default": True,
    }
    account = await create_doc(
        app, "payments.BankAccount", {"bank_name": "Old Bank", "iban": "OLD-IBAN", **bank}
    )
    customer = await create_doc(
        app, "crm.Customer", {"customer_name": "Old Buyer", "tax_id": "OLD-BUYER-TAX"}
    )
    address = {"customer": customer["id"], "kind": "Billing", "city": "Oldtown"}
    address = await create_doc(app, "crm.Address", {"address_line1": "Old Road 2", **address})
    about = {"customer": "Old Buyer", "customer_id": customer["id"]}
    old = await _submitted(
        app,
        SALES_INVOICE,
        await seed_invoice(app, SALES_INVOICE, lines=LINES, delivery_date="2026-02-03", **about),
    )
    before = _text(await _page(app, SALES_INVOICE, old["id"]))
    details = ["Alfa Kft.", "Old Street 1", "OLD-TAX", "Old Bank", "OLD-IBAN", "2026-02-03"]
    buyer = ["Old Buyer", "Old Road 2", "Oldtown", "OLD-BUYER-TAX"]
    assert [text for text in details + buyer if text not in before] == []

    for entity, record, change in (
        (
            "core.Company",
            company,
            {"company_name": "New Kft.", "address_line1": "New Street 1", "tax_id": "NEW-TAX"},
        ),
        ("payments.BankAccount", account, {"bank_name": "New Bank", "iban": "NEW-IBAN"}),
        ("crm.Customer", customer, {"customer_name": "New Buyer", "tax_id": "NEW-BUYER-TAX"}),
        ("crm.Address", address, {"address_line1": "New Road 2", "city": "Newtown"}),
    ):
        changed = await patch_doc(app, entity, record, change)
        assert changed.status_code == 200, changed.text
    admin = await connect_admin()
    try:
        await admin.execute("UPDATE core.tenant SET name = 'New name' WHERE id = $1", tenant_id)
    finally:
        await admin.close()

    assert _text(await _page(app, SALES_INVOICE, old["id"])) == before
    draft = await seed_invoice(
        app, SALES_INVOICE, lines=LINES, **{**about, "customer": "New Buyer"}
    )
    # A draft stores no company yet: it has the name of the workspace, and no bank.
    page = _text(await _page(app, SALES_INVOICE, draft["id"]))
    assert "New name" in page
    assert "New Kft." not in page
    assert "New Bank" not in page
    page = _text(
        await _page(app, SALES_INVOICE, (await _submitted(app, SALES_INVOICE, draft))["id"])
    )
    new = [text.replace("Old", "New").replace("OLD", "NEW") for text in (*details, *buyer)]
    new[0], new[5] = "New Kft.", "New Buyer"
    assert [text for text in new if text not in page] == []
    assert "New name" not in page


async def test_a_purchase_invoice_names_our_company_as_the_buyer(
    printing_tenant: dict[str, Any],
) -> None:
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    await create_doc(app, "core.Company", {"company_name": "Alfa Kft.", "city": "Budapest"})
    draft = await seed_invoice(
        app, PURCHASE_INVOICE, lines=[{**LINES[2], "uom": "pcs"}], party_city="Szeged"
    )
    invoice = await _submitted(app, PURCHASE_INVOICE, draft)
    page = await _page(app, PURCHASE_INVOICE, invoice["id"])
    assert "Buyer Alfa Kft. Budapest" in _text(page)
    assert f"Supplier {invoice['supplier']} Szeged" in _text(page)
    assert "Payment details" not in page
    assert ["Book", "1.5 pcs"] in [row[:2] for row in _rows(page)]


async def test_the_tax_in_the_currency_of_the_ledger(printing_tenant: dict[str, Any]) -> None:
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    draft = await seed_invoice(
        app, SALES_INVOICE, lines=LINES, currency_code="EUR", exchange_rate="1.0835"
    )
    assert "Tax (USD)" not in await _page(app, SALES_INVOICE, draft["id"])
    invoice = await _submitted(app, SALES_INVOICE, draft)
    page = await _page(app, SALES_INVOICE, invoice["id"])
    assert _total(page, "Tax (USD)") == Decimal(invoice["base_tax_total"]) > 0


@pytest.mark.parametrize(
    ("language", "words"), [("en", "Reverse charge"), ("hu", "Fordított adózás")]
)
async def test_a_sale_under_reverse_charge_says_so(
    hu_tenant: dict[str, Any], printing_tenant: dict[str, Any], language: str, words: str
) -> None:
    app = app_for(hu_tenant["users"]["admin"], ("Tenant Admin",))
    settings = "/api/v1/settings/core.TaxSettings"
    version = (await api_request(app, "GET", settings)).json()["version"]
    chosen = await api_request(app, "PATCH", settings, json={"version": version, "provider": "hu"})
    assert chosen.status_code == 200, chosen.text
    await _speak(printing_tenant["tenant_id"], language)
    line = {"item": "Advice", "qty": "1", "rate": "100", "tax_category": "reverse_charge"}
    draft = await seed_invoice(
        app,
        SALES_INVOICE,
        lines=[line],
        tax_country="HU",
        party_country="DE",
        tax_number="DE123456789",
    )
    invoice = await _submitted(app, SALES_INVOICE, draft)
    page = await _page(app, SALES_INVOICE, invoice["id"])
    [advice] = [row for row in _rows(page) if row[0] == "Advice"]
    assert advice[-2] == words
    [taxed] = [row for row in _rows(page) if len(row) == 3 and words.lower() in row[0].lower()]
    assert taxed[2] == words
    assert "27" not in "".join(cell for row in _rows(page) for cell in row)
    assert Decimal(invoice["tax_total"]) == 0


async def test_a_kept_invoice_prints_as_issued_and_an_anonymized_one_without_the_person(
    sales_tenant: dict[str, Any], printing_tenant: dict[str, Any]
) -> None:
    from erp_compliance.common import close_side_pool
    from test_invoicing_personal_data import CUSTOMER, _anonymize, _daily_job, _issued, _keep_for

    tenant_id = printing_tenant["tenant_id"]
    await _enable(tenant_id, "compliance")
    app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    person = {"customer_name": "Eva Example", "tax_id": "TAX-1", "kind": "Person"}
    customer = await create_doc(app, CUSTOMER, person)
    issued = await _issued(app, customer, posting_date="2020-05-05")
    before = _text(await _page(app, SALES_INVOICE, issued["id"]))
    shown = ("Eva Example", "Garden Street 1", "1111 Budapest", "TAX-1")
    assert [text for text in shown if text not in before] == []
    try:
        await _anonymize(app, CUSTOMER, customer["id"])
        assert _text(await _page(app, SALES_INVOICE, issued["id"])) == before
        await _keep_for(app, 1)
        assert (await _daily_job(tenant_id))["records_erased"] == 1
    finally:
        await close_side_pool()
    page = await _page(app, SALES_INVOICE, issued["id"])
    assert [text for text in shown if text in page] == []
    assert "Customer [redacted]" in _text(page)
    # The amounts and the number stay: they are the company's books.
    assert issued["name"] in page
    assert _total(page, "Total") == Decimal(issued["grand_total"])


async def test_hidden_fields_stay_hidden(printing_tenant: dict[str, Any]) -> None:
    """A format prints what its reader may see: by field level, in the lines too."""
    admin_app = app_for(printing_tenant["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(admin_app, SALES_INVOICE, lines=LINES, tax_number="SECRET-1")
    clerk_app = app_for(printing_tenant["users"]["clerk"], ("Invoicing User",))
    hidden = [
        (SALES_INVOICE, "tax_number"),
        (SALES_INVOICE, "grand_total"),
        ("invoicing.SalesInvoiceLine", "rate"),
    ]
    change = "UPDATE meta.field SET permlevel = $1 WHERE entity_key = $2 AND fieldname = $3"
    before = await _page(clerk_app, SALES_INVOICE, invoice["id"])
    db = await connect_admin()
    try:
        await db.executemany(change, [(1, *field) for field in hidden])
        invalidate_all_cached()
        page = await _page(clerk_app, SALES_INVOICE, invoice["id"])
    finally:
        await db.executemany(change, [(0, *field) for field in hidden])
        invalidate_all_cached()
        await db.close()
    assert "SECRET-1" in before
    for text in ("SECRET-1", "Tax number", "Unit price", "349.90", "$0.0035"):
        assert text not in page, text
    assert [row for row in _rows(before) if row[0] == "Total"]
    assert not [row for row in _rows(page) if row[0] == "Total"]
    assert _total(page, "Subtotal") == Decimal(invoice["subtotal"])


async def _titles(tenant_id: UUID) -> list[str]:
    db = await connect_admin()
    try:
        rows = await db.fetch(
            "SELECT title FROM printing.print_format WHERE tenant_id = $1"
            " AND entity_key LIKE 'invoicing.%' ORDER BY title",
            tenant_id,
        )
    finally:
        await db.close()
    return [row["title"] for row in rows]


@pytest.mark.parametrize("printing_first", [True, False])
async def test_the_order_of_enabling_does_not_matter(
    invoicing_tenants: dict[str, Any], services: None, printing_first: bool
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    titles = sorted(item["title"] for item in DEFAULT_FORMATS)
    db = await connect_admin()
    context: Any = SimpleNamespace(connection=TenantConnection(db, tenant_id), tenant_id=tenant_id)
    modules = [printing_module, invoicing_module]
    try:
        await _enable(tenant_id, "printing")
        async with db.transaction():
            await modules[0 if printing_first else 1].on_install(context)
        assert await _titles(tenant_id) == titles
        async with db.transaction():
            for module in modules:
                await module.on_install(context)
                await module.on_upgrade(context, "0.0.1")
        assert await _titles(tenant_id) == titles
    finally:
        await db.close()
        await _forget_formats(tenant_id)


async def test_printing_offers_only_the_formats_of_enabled_modules(
    invoicing_tenants: dict[str, Any], services: None
) -> None:
    tenant_id = invoicing_tenants["tenant_id"]
    await _enable(tenant_id, "printing")
    db = await connect_admin()
    context: Any = SimpleNamespace(connection=TenantConnection(db, tenant_id), tenant_id=tenant_id)
    try:
        await db.execute(
            "UPDATE meta.tenant_module SET state = 'disabled'"
            " WHERE tenant_id = $1 AND module = 'invoicing'",
            tenant_id,
        )
        await printing_module.on_install(context)
        assert await _titles(tenant_id) == []
    finally:
        await db.close()
        await _forget_formats(tenant_id)


async def test_without_printing_there_are_no_formats(invoicing_tenants: dict[str, Any]) -> None:
    """The package is absent from the build: nobody provides the service."""
    before = get_service_registry()
    empty = ServiceRegistry()
    empty.freeze()
    set_service_registry(empty)
    db = await connect_admin()
    try:
        context: Any = SimpleNamespace(connection=db, tenant_id=invoicing_tenants["tenant_id"])
        await invoicing_module.on_install(context)
        await invoicing_module.on_upgrade(context, "0.0.1")
        assert await ensure_default_formats(db, tenant_id=context.tenant_id) == []
        assert await _titles(context.tenant_id) == []
    finally:
        set_service_registry(before)
        await db.close()
