"""Sales metadata contract tests (issue #48).

Pure tests: no database needed. They pin the entity shapes (naming
series, submittable flags, child tables, totals), the stable view
element ids, the kanban board, and the module manifest the YAML sync
consumes.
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


def _fields_for(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("sales", REPO_ROOT)
    return {item.fieldname: item for item in metadata.fields if item.entity_key == entity_key}


def _definition(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("sales", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def test_sales_entity_shapes() -> None:
    metadata = load_module_metadata("sales", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "sales.DeliveryNote",
        "sales.DeliveryNoteLine",
        "sales.ItemPrice",
        "sales.Quotation",
        "sales.QuotationLine",
        "sales.SalesOrder",
        "sales.SalesOrderLine",
    ]
    by_key = {entity.key: entity for entity in metadata.entities}
    assert by_key["sales.Quotation"].table_name == "sales.quotation"
    assert by_key["sales.SalesOrder"].table_name == "sales.sales_order"
    assert by_key["sales.DeliveryNote"].table_name == "sales.delivery_note"
    assert by_key["sales.ItemPrice"].table_name == "sales.item_price"
    for child in (
        "sales.QuotationLine",
        "sales.SalesOrderLine",
        "sales.DeliveryNoteLine",
    ):
        assert by_key[child].is_child is True
    assert by_key["sales.SalesOrder"].is_submittable is True
    assert by_key["sales.DeliveryNote"].is_submittable is True
    for key in (
        "sales.Quotation",
        "sales.QuotationLine",
        "sales.SalesOrderLine",
        "sales.DeliveryNoteLine",
        "sales.ItemPrice",
    ):
        assert by_key[key].is_submittable is False

    quotation = _fields_for("sales.Quotation")
    assert quotation["customer"].required is True
    assert quotation["valid_until"].required is True
    assert quotation["status"].fieldtype == "select"
    assert quotation["lines"].fieldtype == "table"
    for totals in ("subtotal", "discount_total", "tax_total", "grand_total"):
        assert quotation[totals].fieldtype == "currency"

    line = _fields_for("sales.QuotationLine")
    assert set(line) == {
        "amount",
        "discount_percent",
        "item",
        "qty",
        "rate",
        "tax_rate",
    }
    assert line["item"].required is True
    assert line["qty"].required is True

    order = _fields_for("sales.SalesOrder")
    assert order["customer"].required is True
    assert order["order_date"].required is True
    assert order["status"].fieldtype == "select"

    delivery = _fields_for("sales.DeliveryNote")
    assert delivery["customer"].required is True
    assert delivery["sales_order"].required is True
    assert delivery["posting_date"].required is True
    assert delivery["warehouse"].required is True

    delivery_line = _fields_for("sales.DeliveryNoteLine")
    assert delivery_line["sales_order_line"].fieldtype == "data"
    assert delivery_line["item"].required is True
    assert delivery_line["qty"].required is True

    price = _fields_for("sales.ItemPrice")
    assert price["item"].required is True
    assert price["currency_code"].required is True
    assert price["price"].required is True


def test_sales_totals_stay_visible() -> None:
    """Totals and links are writable metadata (reads, lists and prints see
    them); the module recomputes them post-write instead of hiding them
    behind ``read_only`` (which the engine excludes from SELECTs).
    """
    for entity_key in (
        "sales.Quotation",
        "sales.SalesOrder",
        "sales.DeliveryNote",
    ):
        fields = _fields_for(entity_key)
        for totals in ("subtotal", "discount_total", "tax_total", "grand_total"):
            assert fields[totals].read_only is False, (entity_key, totals)
    assert _fields_for("sales.SalesOrder")["status"].read_only is False
    assert _fields_for("sales.DeliveryNote")["stock_entry"].read_only is False


def test_sales_links_never_target_masterdata_or_children() -> None:
    """Optional modules stay optional: no field targets masterdata, and no
    link targets a child table (the engine refuses child links).
    """
    for entity_key in (
        "sales.Quotation",
        "sales.QuotationLine",
        "sales.SalesOrder",
        "sales.SalesOrderLine",
        "sales.DeliveryNote",
        "sales.DeliveryNoteLine",
        "sales.ItemPrice",
    ):
        for field in _fields_for(entity_key).values():
            options = json.loads(field.options) if field.options else {}
            target = options.get("target", "") if isinstance(options, dict) else ""
            assert not str(target).startswith("masterdata."), entity_key
            assert not str(target).endswith("Line"), (entity_key, target)


def test_sales_views_have_stable_ids() -> None:
    metadata = load_module_metadata("sales", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "sales.Quotation.form",
        "sales.Quotation.list",
        "sales.SalesOrder.form",
        "sales.SalesOrder.list",
        "sales.SalesOrder.kanban",
        "sales.DeliveryNote.form",
        "sales.DeliveryNote.list",
        "sales.ItemPrice.form",
        "sales.ItemPrice.list",
    }
    form = next(view for view in metadata.views if view.key == "sales.SalesOrder.form")
    assert form.entity_key == "sales.SalesOrder"
    assert form.view_type == "form"
    form_ids = _ids(json.loads(form.layout))
    for stable_id in (
        "tab_details",
        "sec_main",
        "f_customer",
        "f_order_date",
        "f_lines",
        "f_grand_total",
    ):
        assert stable_id in form_ids
    assert len(form_ids) == len(set(form_ids)), "view element ids must be unique"

    kanban = next(view for view in metadata.views if view.key == "sales.SalesOrder.kanban")
    assert kanban.entity_key == "sales.SalesOrder"
    assert kanban.view_type == "kanban"
    assert "To Deliver" in json.dumps(json.loads(kanban.layout))


def test_sales_manifest_declares_feature_contract() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "sales" / "module.yaml")
    assert manifest.name == "sales"
    assert manifest.python_package == "erp_sales"
    assert manifest.api_prefix == "/api/v1/sales"
    assert "sales.pricing" in manifest.provides_features
    assert sorted(manifest.required_names) == ["crm", "inventory"]
    assert [(entry.feature, entry.fallback) for entry in manifest.uses] == [
        ("masterdata.currency", "skip"),
        ("printing.formats", "skip"),
    ]
    assert [entry.label for entry in manifest.navigation] == [
        "Quotations",
        "Sales Orders",
        "Delivery Notes",
        "Item Prices",
    ]
    assert {entry.entity for entry in manifest.navigation} == {
        "sales.Quotation",
        "sales.SalesOrder",
        "sales.DeliveryNote",
        "sales.ItemPrice",
    }
    assert {entry.section for entry in manifest.navigation} == {"Sales"}
