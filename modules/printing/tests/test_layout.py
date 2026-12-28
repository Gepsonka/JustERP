"""The shipped documents: one look, stored amounts, nothing that is hidden (issue #526)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from html import unescape
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest
from erp_core.definitions.loader import load_definitions, module_folders
from erp_invoicing.fixtures import DEFAULT_FORMATS as INVOICING
from erp_payments.fixtures import DEFAULT_FORMATS as PAYMENTS
from erp_printing.layout import document_template, print_texts
from erp_printing.sandbox import render_html
from erp_printing.service import build_template_context
from erp_purchasing.fixtures import DEFAULT_FORMATS as PURCHASING
from erp_sales.fixtures import DEFAULT_FORMATS as SALES

SHIPPED: Final = {item["key"]: item for item in (*INVOICING, *PAYMENTS, *SALES, *PURCHASING)}
SALES_INVOICE: Final = "invoicing.sales_invoice.standard"
PURCHASE_INVOICE: Final = "invoicing.purchase_invoice.standard"
RECEIPT: Final = "payments.payment_entry.receipt"
MODULES: Final = Path(__file__).resolve().parents[2]


def printed(
    key: str,
    document: Mapping[str, Any],
    language: str | None = None,
    titles: Mapping[str, str] | None = None,
    submittable: bool = True,
) -> str:
    """The text a shipped format prints for ``document``, a space between two values."""
    shipped = SHIPPED[key]
    context = build_template_context(
        document,
        format_title=shipped["title"],
        entity_key=shipped["entity_key"],
        template_version=1,
        tenant_id=UUID(int=1),
        tenant_name="Seller Ltd",
        language=language,
        titles=titles,
        submittable=submittable,
    )
    page = render_html(document_template(shipped["layout"]), context)
    text = unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", page)).strip())
    assert text.startswith("Seller Ltd ")
    return text.removeprefix("Seller Ltd ")


def _tax(code: str, rate: str, **more: Any) -> dict[str, Any]:
    row = {"tax_code": code, "tax_category": "standard", "rate": rate, "reverse_charge": False}
    return {**row, "taxable_base": "10.00", "tax_amount": "0.00", "exemption_reason": None, **more}


REVERSE: Final = _tax(
    "HU-REVERSE", "27", tax_category="reverse_charge", reverse_charge=True, tax_amount="2.70"
)


def _fields(entity_key: str) -> dict[str, dict[str, Any]]:
    module = entity_key.partition(".")[0]
    for shipped in load_definitions(module_folders(module, MODULES / module)).entities:
        if shipped.definition.key == entity_key:
            return {field["name"]: field for field in shipped.definition.to_json()["fields"]}
    raise AssertionError(f"no entity {entity_key}")


def _shown(layout: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Every value of the document itself that a layout prints."""
    if "party" in layout:
        yield {"field": layout["party"]["field"]}
        yield from layout["party"].get("fields", ())
    for part in ("facts", "totals", "after_totals"):
        yield from layout.get(part, ())
    if "notes" in layout:
        yield layout["notes"]


@pytest.mark.parametrize("key", SHIPPED)
def test_a_format_prints_fields_its_document_has(key: str) -> None:
    """And each as what it is: a misspelled field would be left out without a word."""
    kinds = {"currency": "money", "date": "date", "percent": "percent", "select": "option"}
    layout, fields = SHIPPED[key]["layout"], _fields(SHIPPED[key]["entity_key"])
    checks = [(item, fields) for item in _shown(layout)]
    if "lines" in layout:
        rows = _fields(fields[layout["lines"]["field"]]["target"])
        checks += [(item, rows) for item in layout["lines"]["columns"]]
    if "taxes" in layout:
        assert fields[layout["taxes"]]["type"] == "table"
    for item, known in checks:
        kind = kinds.get(known[item["field"]]["type"])
        assert kind is None or item["kind"] in (kind, "tax_rate"), item


@pytest.mark.parametrize("language", [None, "hu"])
@pytest.mark.parametrize("key", SHIPPED)
def test_what_is_missing_takes_its_label_with_it(key: str, language: str | None) -> None:
    """Whoever may see nothing but the document gets its heading, not empty texts."""
    module = SHIPPED[key]["entity_key"].partition(".")[0]
    headings = {
        text for name, text in print_texts(f"{module}.X", language).items() if name != "options"
    }
    heading, _, number = printed(key, {"name": "DOC-1"}, language).partition(" DOC-1")
    assert heading in headings
    assert number.strip() in ({""} | headings)


@pytest.mark.parametrize("key", SHIPPED)
def test_every_text_exists_in_both_languages(key: str) -> None:
    template = document_template(SHIPPED[key]["layout"])
    english, hungarian = (
        print_texts(SHIPPED[key]["entity_key"], language) for language in ("en", "hu")
    )
    used = set(re.findall(r"texts\.(\w+)", template))
    assert used <= english.keys()
    assert english.keys() == hungarian.keys()
    assert english["options"].keys() == hungarian["options"].keys()


def test_a_regional_language_uses_the_texts_of_its_language() -> None:
    assert print_texts("invoicing.SalesInvoice", "hu-HU")["sales_invoice"] == "Számla"
    assert print_texts("invoicing.SalesInvoice", "xx")["sales_invoice"] == "Invoice"
    assert print_texts("no_such_module.Thing", "hu")["due_date"] == "Fizetési határidő"


def test_amounts_keep_every_digit() -> None:
    document = {
        "currency_code": "USD",
        "lines": [{"item": "Screw", "qty": "1500.125", "rate": "0.0035"}],
        "grand_total": "9999999999999999.99",
    }
    text = printed(SALES_INVOICE, document)
    assert "Screw 1,500.125 $0.0035" in text
    assert "Total $9,999,999,999,999,999.99" in text
    text = printed(SALES_INVOICE, {**document, "currency_code": "HUF"}, "hu")
    assert "Screw 1 500,125 0,0035 Ft" in text
    assert "Végösszeg 9 999 999 999 999 999,99 Ft" in text


def test_an_amount_whose_currency_is_hidden_names_none() -> None:
    assert printed(SALES_INVOICE, {"grand_total": "1250.50"}).endswith("Total 1,250.5")


@pytest.mark.parametrize(
    ("line", "taxes", "expected"),
    [
        # The rate the tax was computed with, whatever the rest says.
        (
            {"applied_tax_rate": "27", "reverse_charge": False, "tax_rate": None},
            [_tax("HU-27", "27"), _tax("HU-5", "5")],
            "27%",
        ),
        (
            {"applied_tax_rate": "0", "reverse_charge": False, "tax_rate": "5"},
            [_tax("HU-5", "5")],
            "0%",
        ),
        # The buyer accounts for the tax: the invoice does not charge the rate it has.
        (
            {"applied_tax_rate": "27", "reverse_charge": True, "tax_rate": None},
            [_tax("HU-27", "27"), REVERSE],
            "Reverse charge",
        ),
        # Whether it does is hidden from the person who prints.
        ({"applied_tax_rate": "27", "tax_rate": None}, [_tax("HU-27", "27")], "\u2013"),
        # The same for an invoice from before the rate was stored.
        ({"tax_rate": None}, [REVERSE], "Reverse charge"),
        (
            {"tax_rate": None, "tax_category": "reverse_charge"},
            [_tax("HU-27", "27"), REVERSE],
            "Reverse charge",
        ),
        ({"tax_rate": "27"}, [_tax("HU-27", "27"), REVERSE], "\u2013"),
        # An invoice from before it was stored.
        ({"applied_tax_rate": None, "tax_rate": None}, [_tax("HU-27", "27")], "27%"),
        # One row: whatever the line says, its tax is in that row.
        ({"tax_rate": "0"}, [_tax("HU-27", "27")], "27%"),
        ({"tax_rate": None}, [_tax("HU-27", "27")], "27%"),
        # The category of the line is in one row only.
        (
            {"tax_rate": None, "tax_category": "exempt"},
            [_tax("HU-27", "27"), _tax("HU-0", "0", tax_category="exempt")],
            "0%",
        ),
        # Its own rate.
        ({"tax_rate": "7.5"}, [_tax("simple-27", "27"), _tax("simple-7.5", "7.5")], "7.5%"),
        # The simple provider takes no rate as none.
        ({"tax_rate": "0"}, [_tax("simple-27", "27"), _tax("simple-0", "0")], "0%"),
        ({"tax_rate": None}, [_tax("simple-27", "27"), _tax("simple-0", "0")], "0%"),
        # A country pack may have taxed it with either: better nothing than a guess.
        ({"tax_rate": "0"}, [_tax("HU-27", "27"), _tax("HU-5", "5")], "\u2013"),
        (
            {"tax_rate": None, "tax_category": "standard"},
            [_tax("HU-27", "27"), _tax("HU-5", "5")],
            "standard",
        ),
    ],
)
def test_the_tax_rate_of_a_line_is_never_a_guess(
    line: dict[str, Any], taxes: list[dict[str, Any]], expected: str
) -> None:
    document = {"lines": [{"item": "Chair", **line}], "tax_breakdown": taxes}
    assert f"Chair {expected} Tax rate Taxable amount" in printed(SALES_INVOICE, document)


def test_the_tax_of_a_reverse_charge_is_not_shown_as_charged() -> None:
    row = {**REVERSE, "exemption_reason": "Article 194"}
    text = printed(PURCHASE_INVOICE, {"tax_breakdown": [row], "tax_total": "0.00"})
    assert "Tax Reverse charge \u2013 Article 194 10 Reverse charge" in text
    assert "27" not in text
    assert "2.7" not in text
    for reason in ("Ford\u00edtott ad\u00f3z\u00e1s (reverse charge)", None):  # its name, once
        text = printed(PURCHASE_INVOICE, {"tax_breakdown": [{**row, "exemption_reason": reason}]})
        assert f"Tax {reason or 'Reverse charge'} 10 Reverse charge" in text
    del row["reverse_charge"]  # hidden from the person: nobody knows whether it is charged
    text = printed(PURCHASE_INVOICE, {"tax_breakdown": [row]})
    assert "2.7" not in text.replace("27%", "")


def test_a_column_nobody_has_is_left_out() -> None:
    document = {"discount_total": "0.00", "lines": [{"item": "A", "discount_percent": "0"}]}
    assert "Discount" not in printed(SALES_INVOICE, document)
    document["discount_total"] = "5.00"
    assert "Item Discount A 0%" in printed(SALES_INVOICE, document)
    del document["discount_total"]
    assert "Discount" not in printed(SALES_INVOICE, document)


def test_the_exchange_rate_needs_two_currencies() -> None:
    document = {"exchange_rate": "405.25", "currency_code": "EUR", "base_currency": "HUF"}
    assert "Exchange rate 1 EUR = 405.25 HUF" in printed(SALES_INVOICE, document)
    assert "Árfolyam 1 EUR = 405,25 HUF" in printed(RECEIPT, document, "hu")
    for change in ({"base_currency": "EUR"}, {"base_currency": None}, {"currency_code": ""}):
        assert "Exchange rate" not in printed(SALES_INVOICE, {**document, **change})


def test_only_a_submitted_invoice_has_something_due() -> None:
    document = {"outstanding_amount": "0.00", "currency_code": "EUR"}
    assert "Still due" not in printed(SALES_INVOICE, {**document, "docstatus": 0})
    assert "Still due €0.00" in printed(SALES_INVOICE, {**document, "docstatus": 1})
    assert "Still due" not in printed(SALES_INVOICE, {**document, "docstatus": 2})


def test_a_cancelled_document_says_so_in_its_text() -> None:
    """The watermark may be switched off."""
    for key in SHIPPED:
        assert "has been cancelled" in printed(key, {"docstatus": 2})
        assert "törölték" in printed(key, {"docstatus": 2}, "hu")
        assert "cancelled" not in printed(key, {"docstatus": 1})


def test_a_payment_out_is_no_receipt() -> None:
    received = {"payment_type": "Receive", "party": "ACME", "name": "PAY-1"}
    assert printed(RECEIPT, received) == "Payment receipt PAY-1 Received from ACME"
    paid = {**received, "payment_type": "Pay"}
    assert printed(RECEIPT, paid) == "Payment voucher PAY-1 Paid to ACME"


def test_what_a_person_wrote_is_no_markup() -> None:
    document = {"customer": "<b>A & B</b>", "remarks": "{{ 7 * 7 }}<script>x</script>"}
    shipped = SHIPPED[SALES_INVOICE]
    context = build_template_context(
        document,
        format_title="T",
        entity_key=shipped["entity_key"],
        template_version=1,
        tenant_id=UUID(int=1),
        tenant_name="S",
    )
    page = render_html(document_template(shipped["layout"]), context)
    assert "&lt;b&gt;A &amp; B&lt;/b&gt;" in page
    assert "{{ 7 * 7 }}&lt;script&gt;" in page


def test_the_taxes_go_by_rate() -> None:
    taxes = [_tax("zero", "0"), _tax("full", "27"), _tax("low", "5"), _tax("mid", "18.00")]
    text = printed(SALES_INVOICE, {"name": "S-1", "currency_code": "HUF", "tax_breakdown": taxes})
    assert re.findall(r"(\d+)\s?%", text) == ["0", "5", "18", "27"]


LINKED: Final = {
    "sales.quotation.standard": ("customer",),
    "sales.sales_order.standard": ("customer",),
    "sales.delivery_note.standard": ("customer", "sales_order"),
    "purchasing.purchase_order.standard": ("supplier",),
    "purchasing.purchase_receipt.standard": ("supplier", "purchase_order", "warehouse"),
}


@pytest.mark.parametrize("key", LINKED)
def test_links_print_their_title_or_nothing(key: str) -> None:
    """Never the id; without a title the label and the column go too."""
    ids = {name: str(UUID(int=place)) for place, name in enumerate((*LINKED[key], "item"), 10)}
    rows = [{"item": ids["item"], "qty": "1"}, {"item": str(UUID(int=99)), "qty": "2"}]
    document = {"name": "D-1", **{name: ids[name] for name in LINKED[key]}, "lines": rows}
    texts = print_texts(SHIPPED[key]["entity_key"], None)
    titles = {value: f"Title of {name}" for name, value in ids.items()}
    shown, hidden = printed(key, document, titles=titles), printed(key, document)
    for name in ids:
        assert f"{texts[name]} " in shown
        assert f"Title of {name}" in shown
        assert f"{texts[name]} " not in hidden.partition("D-1")[2]
    assert "00000000-" not in shown + hidden


def test_every_link_a_format_prints_is_printed_as_one() -> None:
    for shipped in SHIPPED.values():
        fields, layout = _fields(shipped["entity_key"]), shipped["layout"]
        shown = [layout.get("party", {}), *_shown(layout)]
        checks = [(item, fields) for item in shown if "label" in item]
        if "lines" in layout:
            rows = _fields(fields[layout["lines"]["field"]]["target"])
            checks += [(item, rows) for item in layout["lines"]["columns"]]
        for item, known in checks:
            is_link = known[item["field"]]["type"] == "link"
            assert is_link == (item.get("kind") == "link"), (shipped["key"], item)


def test_the_head_has_a_place_for_the_seller() -> None:
    """Under the name, once a tenant has an address, a tax number and a bank account."""
    context = build_template_context(
        {"name": "S-1"},
        format_title="",
        entity_key="invoicing.SalesInvoice",
        template_version=1,
        tenant_id=UUID(int=1),
        tenant_name="Seller Ltd",
    )
    context["tenant"]["details"] = ["1 Main Street", "Tax number 1"]
    page = render_html(document_template(SHIPPED[SALES_INVOICE]["layout"]), context)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", page)).strip()
    assert text.startswith("Seller Ltd 1 Main Street Tax number 1 Invoice")


@pytest.mark.parametrize("key", SHIPPED)
def test_a_draft_says_so_in_its_text(key: str) -> None:
    """The watermark can be switched off; a draft must not pass for the real thing."""
    assert "This is a draft" in printed(key, {"docstatus": 0})
    assert "Ez egy piszkozat" in printed(key, {"docstatus": 0}, "hu")
    for document, submittable in (({"docstatus": 1}, True), ({"docstatus": 2}, True), ({}, True)):
        assert "draft" not in printed(key, document, submittable=submittable)
    # A quotation has no submit: it is never a draft.
    assert "draft" not in printed(key, {"docstatus": 0}, submittable=False)
