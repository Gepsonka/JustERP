"""Invoicing metadata contract tests (issue #60).

Pure tests: no database needed. They pin the entity shapes (submittable
invoices, child lines, the singleton settings), the stable view element
ids, the module manifest the YAML sync consumes, and the English
catalog namespace.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _ids(nodes: list[Any]) -> list[str]:
    """Stable ids in document order (both children shapes from §7.4/§10.2)."""
    found: list[str] = []
    for node in nodes:
        assert isinstance(node, dict)
        direct = node.get("id")
        if isinstance(direct, str):
            found.append(direct)
        for value in node.values():
            if isinstance(value, dict):
                nested_id = value.get("id")
                if isinstance(nested_id, str):
                    found.append(nested_id)
                nested = value.get("children")
                if isinstance(nested, list):
                    found.extend(_ids(nested))
        children = node.get("children")
        if isinstance(children, list):
            found.extend(_ids(children))
    return found


def _definition(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("invoicing", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def test_invoicing_entity_shapes() -> None:
    metadata = load_module_metadata("invoicing", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "invoicing.InvoiceSettings",
        "invoicing.PurchaseInvoice",
        "invoicing.PurchaseInvoiceLine",
        "invoicing.PurchaseInvoiceTax",
        "invoicing.SalesInvoice",
        "invoicing.SalesInvoiceLine",
        "invoicing.SalesInvoiceTax",
    ]
    sales = _definition("invoicing.SalesInvoice")
    purchase = _definition("invoicing.PurchaseInvoice")
    assert sales.get("submittable", False) is True
    assert purchase.get("submittable", False) is True
    fields = {item["name"]: item for item in sales["fields"]}
    assert fields["status"]["allow_on_submit"] is True
    assert fields["status"]["options"]["choices"] == [
        "Draft",
        "Unpaid",
        "Partially Paid",
        "Paid",
        "Cancelled",
    ]
    assert fields["outstanding_amount"]["read_only"] is True
    assert fields["outstanding_amount"]["allow_on_submit"] is True
    line = _definition("invoicing.SalesInvoiceLine")
    line_fields = {item["name"]: item for item in line["fields"]}
    assert line_fields["income_account"]["target"] == "accounting.Account"
    assert line_fields["tax_rate"]["type"] == "percent"
    assert line_fields["tax_category"]["type"] == "data"
    assert fields["tax_breakdown"]["type"] == "table"
    assert fields["tax_breakdown"]["read_only"] is True
    settings = _definition("invoicing.InvoiceSettings")
    assert settings.get("singleton", False) is True
    settings_fields = {item["name"] for item in settings["fields"]}
    assert settings_fields == {
        "base_currency",
        "receivable_account",
        "income_account",
        "tax_payable_account",
        "payable_account",
        "expense_account",
        "tax_receivable_account",
        "retention_years",
    }


def test_invoicing_views_keep_stable_element_ids() -> None:
    metadata = load_module_metadata("invoicing", REPO_ROOT)
    views = {view.key: view for view in metadata.views}
    form_ids = _ids(json.loads(views["invoicing.SalesInvoice.form"].layout))
    for element in ("tab_details", "sec_main", "sec_lines", "sec_totals", "f_lines"):
        assert element in form_ids
    list_ids = _ids(json.loads(views["invoicing.SalesInvoice.list"].layout))
    assert {"tbl_sales_invoices", "c_customer", "c_status", "c_grand_total"} <= set(list_ids)
    settings_ids = _ids(json.loads(views["invoicing.InvoiceSettings.form"].layout))
    assert {"sec_currency", "f_base_currency", "f_receivable_account"} <= set(settings_ids)
    assert set(views) == {
        "invoicing.SalesInvoice.form",
        "invoicing.SalesInvoice.list",
        "invoicing.PurchaseInvoice.form",
        "invoicing.PurchaseInvoice.list",
        "invoicing.InvoiceSettings.form",
    }


def test_invoicing_manifest() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "invoicing" / "module.yaml")
    assert manifest.name == "invoicing"
    assert manifest.api_prefix == "/api/v1/invoicing"
    assert "accounting" in {entry.split()[0] for entry in manifest.depends}
    assert "invoicing.invoices" in manifest.provides_features
    used = {use.feature for use in manifest.uses}
    assert {
        "tax.engine",
        "masterdata.currency",
        "sales.invoice_sources",
        "purchasing.invoice_sources",
        "printing.formats",
    } <= used
    assert {
        "SalesInvoice",
        "SalesInvoiceLine",
        "PurchaseInvoice",
        "PurchaseInvoiceLine",
        "SalesInvoiceTax",
        "PurchaseInvoiceTax",
        "InvoiceSettings",
    } <= set(manifest.provides_entities)
    navigation = {entry.entity for entry in manifest.navigation if entry.entity}
    assert navigation == {
        "invoicing.SalesInvoice",
        "invoicing.PurchaseInvoice",
        "invoicing.InvoiceSettings",
    }


def test_invoicing_catalog_keys_use_the_module_namespace() -> None:
    catalog = json.loads(
        (
            REPO_ROOT / "modules" / "invoicing" / "src" / "erp_invoicing" / "i18n" / "en.json"
        ).read_text()
    )
    keys = {key for key in catalog if not key.startswith("_")}
    assert keys
    assert all(key.startswith("invoicing.") for key in keys)


def test_invoice_server_default_flags_survive_real_metadata_compilation() -> None:
    """The shipped YAML flags reach the compiled fields the web form reads."""
    from dataclasses import asdict

    from erp_core.metadata.compiler import compile_entity_document

    metadata = load_module_metadata("invoicing", REPO_ROOT)
    for entity_key in ("invoicing.SalesInvoice", "invoicing.PurchaseInvoice"):
        entity = next(item for item in metadata.entities if item.key == entity_key)
        fields = [asdict(item) for item in metadata.fields if item.entity_key == entity_key]
        compiled = compile_entity_document(
            entity={**asdict(entity), "is_active": True},
            fields=fields,
            entity_patches=[],
            customizations=[],
            views=[],
            version=1,
        )
        by_name = {field.name: field for field in compiled.fields}
        assert by_name["currency_code"].server_default is True
        assert by_name["tax_country"].server_default is True
