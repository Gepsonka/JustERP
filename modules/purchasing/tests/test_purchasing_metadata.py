"""Purchasing metadata contract tests (issue #49).

Pure tests: no database needed. They pin the entity shapes (including
the child tables and the approval workflow), the stable view element
ids, and the module manifest the YAML sync consumes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from erp_core.metadata.sync import load_module_metadata
from erp_core.metadata.workflows import normalize_workflow
from erp_core.modules.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_DIR = REPO_ROOT / "modules" / "purchasing"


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
    metadata = load_module_metadata("purchasing", REPO_ROOT)
    return {item.fieldname: item for item in metadata.fields if item.entity_key == entity_key}


def _definition(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("purchasing", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def _target_of(entity_key: str, field_name: str) -> str:
    fields = {item["name"]: item for item in _definition(entity_key)["fields"]}
    return str(fields[field_name].get("target", ""))


def test_purchasing_entity_shapes() -> None:
    metadata = load_module_metadata("purchasing", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "purchasing.PurchaseOrder",
        "purchasing.PurchaseOrderLine",
        "purchasing.PurchaseReceipt",
        "purchasing.PurchaseReceiptLine",
        "purchasing.PurchasingSettings",
        "purchasing.Supplier",
    ]
    by_key = {entity.key: entity for entity in metadata.entities}
    assert by_key["purchasing.Supplier"].table_name == "purchasing.supplier"
    assert by_key["purchasing.PurchaseOrder"].table_name == "purchasing.purchase_order"
    assert by_key["purchasing.PurchaseOrderLine"].table_name == "purchasing.purchase_order_line"
    assert by_key["purchasing.PurchaseOrderLine"].is_child is True
    assert by_key["purchasing.PurchaseReceipt"].table_name == "purchasing.purchase_receipt"
    assert by_key["purchasing.PurchaseReceiptLine"].table_name == (
        "purchasing.purchase_receipt_line"
    )
    assert by_key["purchasing.PurchaseReceiptLine"].is_child is True
    assert by_key["purchasing.PurchaseOrder"].is_submittable is True
    assert by_key["purchasing.PurchaseReceipt"].is_submittable is True
    for key in (
        "purchasing.Supplier",
        "purchasing.PurchaseOrderLine",
        "purchasing.PurchaseReceiptLine",
    ):
        assert by_key[key].is_submittable is False

    order = _fields_for("purchasing.PurchaseOrder")
    assert set(order) >= {
        "supplier",
        "order_date",
        "required_by_date",
        "currency_code",
        "status",
        "subtotal",
        "tax_total",
        "grand_total",
        "exchange_rate",
        "approval_cents",
        "approval_limit_cents",
        "lines",
    }
    assert order["lines"].fieldtype == "table"
    assert order["supplier"].fieldtype == "link"
    assert _target_of("purchasing.PurchaseOrder", "lines") == "purchasing.PurchaseOrderLine"
    assert _target_of("purchasing.PurchaseOrder", "supplier") == "purchasing.Supplier"

    order_line = _fields_for("purchasing.PurchaseOrderLine")
    assert set(order_line) >= {
        "item",
        "qty",
        "rate",
        "tax_rate",
        "amount",
    }
    assert "received_qty" not in order_line
    assert order_line["item"].fieldtype == "link"
    assert _target_of("purchasing.PurchaseOrderLine", "item") == "inventory.Item"

    receipt = _fields_for("purchasing.PurchaseReceipt")
    assert set(receipt) >= {
        "supplier",
        "purchase_order",
        "posting_date",
        "warehouse",
        "stock_entry",
        "lines",
    }
    assert receipt["lines"].fieldtype == "table"
    assert _target_of("purchasing.PurchaseReceipt", "lines") == "purchasing.PurchaseReceiptLine"
    assert _target_of("purchasing.PurchaseReceipt", "purchase_order") == (
        "purchasing.PurchaseOrder"
    )
    assert _target_of("purchasing.PurchaseReceipt", "warehouse") == "inventory.Warehouse"
    assert _target_of("purchasing.PurchaseReceipt", "stock_entry") == "inventory.StockEntry"


def test_purchasing_manifest() -> None:
    manifest = load_manifest(MODULE_DIR / "module.yaml")
    assert manifest.name == "purchasing"
    assert [req.name for req in manifest.requirements] == ["inventory"]
    assert "core" not in [req.name for req in manifest.requirements]
    raw = yaml.safe_load((MODULE_DIR / "module.yaml").read_text())
    assert raw["provides"]["features"] == ["purchasing.orders", "purchasing.invoice_sources"]
    assert {use["feature"]: use["fallback"] for use in raw["uses"]} == {
        "masterdata.currency": "skip",
        "invoicing.invoices": "skip",
        "printing.formats": "skip",
    }
    assert raw["api_prefix"] == "/api/v1/purchasing"
    assert [entry["entity"] for entry in raw["navigation"]] == [
        "purchasing.Supplier",
        "purchasing.PurchaseOrder",
        "purchasing.PurchaseReceipt",
        "purchasing.PurchasingSettings",
    ]


def test_purchasing_workflow_matches_architecure_example() -> None:
    raw = yaml.safe_load(
        (MODULE_DIR / "metadata" / "workflows" / "purchase_order_approval.yaml").read_text()
    )
    assert raw["entity"] == "purchasing.PurchaseOrder"
    normalized = normalize_workflow(dict(raw), source="purchase_order_approval.yaml")
    states = {state["name"]: state for state in normalized["states"]}
    assert states["Draft"]["docstatus"] == 0
    assert states["Pending Approval"]["docstatus"] == 0
    assert states["Approved"]["docstatus"] == 1
    assert states["Rejected"]["docstatus"] == 0
    assert states["Cancelled"]["docstatus"] == 2
    transitions = {(item["from"], item["name"]): item for item in normalized["transitions"]}
    assert transitions[("Draft", "Submit for Approval")]["to"] == "Pending Approval"
    small = transitions[("Pending Approval", "Approve")]
    assert small["to"] == "Approved"
    assert small["roles"] == ["Purchase Manager"]
    big = transitions[("Pending Approval", "Approve (Director)")]
    assert big["to"] == "Approved"
    assert big["roles"] == ["Director"]
    reject = transitions[("Pending Approval", "Reject")]
    assert reject["to"] == "Rejected"
    assert reject["require_comment"] is True
    revise = transitions[("Rejected", "Revise")]
    assert (revise["to"], revise["roles"]) == ("Draft", ["Purchase User"])
    assert transitions[("Approved", "Cancel")]["to"] == "Cancelled"

    metadata = load_module_metadata("purchasing", REPO_ROOT)
    assert len(metadata.workflows) == 1
    assert metadata.workflows[0].entity_key == "purchasing.PurchaseOrder"


def test_purchasing_view_ids_are_stable() -> None:
    metadata = load_module_metadata("purchasing", REPO_ROOT)
    views = {view.key: view for view in metadata.views}
    assert sorted(views) == [
        "purchasing.PurchaseOrder.form",
        "purchasing.PurchaseOrder.kanban",
        "purchasing.PurchaseOrder.list",
        "purchasing.PurchaseReceipt.form",
        "purchasing.PurchaseReceipt.list",
        "purchasing.PurchasingSettings.form",
        "purchasing.Supplier.form",
        "purchasing.Supplier.list",
    ]
    for key, view in views.items():
        found = _ids(json.loads(view.layout))
        assert found, f"{key} has no stable ids"
        assert len(found) == len(set(found)), f"{key} view element ids must be unique"
    form_ids = _ids(json.loads(views["purchasing.PurchaseOrder.form"].layout))
    for stable_id in ("tab_details", "sec_main", "f_supplier", "f_lines", "f_grand_total"):
        assert stable_id in form_ids
    kanban_node = json.loads(views["purchasing.PurchaseOrder.kanban"].layout)[0]["kanban"]
    assert kanban_node["group_by"] == "workflow_state"
    assert kanban_node["column_order"] == [
        "Draft",
        "Pending Approval",
        "Approved",
        "Rejected",
        "Cancelled",
    ]


def test_the_name_of_a_supplier_is_personal() -> None:
    """A supplier can be a sole trader."""
    assert _fields_for("purchasing.Supplier")["supplier_name"].personal_data
