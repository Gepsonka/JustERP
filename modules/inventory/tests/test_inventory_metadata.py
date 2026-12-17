"""Inventory metadata contract tests (issue #50).

Pure tests: no database needed. They pin the entity shapes (including
the ledger block and the child table), the stable view element ids, and
the module manifest the YAML sync consumes.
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
    metadata = load_module_metadata("inventory", REPO_ROOT)
    return {item.fieldname: item for item in metadata.fields if item.entity_key == entity_key}


def _definition(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("inventory", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def test_inventory_entity_shapes() -> None:
    metadata = load_module_metadata("inventory", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "inventory.Bin",
        "inventory.Item",
        "inventory.StockEntry",
        "inventory.StockEntryLine",
        "inventory.StockLedgerEntry",
        "inventory.Warehouse",
    ]
    by_key = {entity.key: entity for entity in metadata.entities}
    assert by_key["inventory.Item"].table_name == "inventory.item"
    assert by_key["inventory.Warehouse"].table_name == "inventory.warehouse"
    assert by_key["inventory.StockEntry"].table_name == "inventory.stock_entry"
    assert by_key["inventory.StockEntryLine"].table_name == "inventory.stock_entry_line"
    assert by_key["inventory.StockEntryLine"].is_child is True
    assert by_key["inventory.StockLedgerEntry"].table_name == "inventory.stock_ledger_entry"
    assert by_key["inventory.Bin"].table_name == "inventory.stock_ledger_entry_balance"
    assert by_key["inventory.StockEntry"].is_submittable is True
    for key in (
        "inventory.Item",
        "inventory.Warehouse",
        "inventory.Bin",
        "inventory.StockLedgerEntry",
    ):
        assert by_key[key].is_submittable is False

    item = _fields_for("inventory.Item")
    assert set(item) == {
        "item_code",
        "item_name",
        "description",
        "uom",
        "is_stock_item",
        "reorder_level",
        "reorder_qty",
        "disabled",
    }
    assert item["item_code"].required is True
    assert item["item_code"].unique_field is True
    assert item["item_name"].required is True

    warehouse = _fields_for("inventory.Warehouse")
    assert warehouse["warehouse_name"].required is True
    assert warehouse["parent_warehouse"].fieldtype == "link"
    assert warehouse["company"].fieldtype == "link"

    entry = _fields_for("inventory.StockEntry")
    assert entry["entry_type"].fieldtype == "select"
    assert entry["posting_date"].required is True
    assert entry["lines"].fieldtype == "table"

    line = _fields_for("inventory.StockEntryLine")
    assert set(line) == {"item", "qty", "source_warehouse", "target_warehouse"}
    assert line["item"].required is True
    assert line["qty"].required is True

    assert set(_fields_for("inventory.Bin")) == {"warehouse", "item", "qty"}


def test_inventory_ledger_block() -> None:
    ledger = _definition("inventory.StockLedgerEntry")["ledger"]
    assert list(ledger["dimensions"]) == ["warehouse", "item"]
    assert list(ledger["amounts"]) == ["qty"]
    assert ledger.get("allow_negative", False) is False
    for key in (
        "inventory.Item",
        "inventory.Warehouse",
        "inventory.StockEntry",
        "inventory.StockEntryLine",
        "inventory.Bin",
    ):
        assert "ledger" not in _definition(key)


def test_inventory_item_uom_is_plain_code() -> None:
    """Item UOM stays a plain code, never a link (§9.12).

    masterdata is an optional `uses` feature, not a dependency, so no
    field may target it — the submit path validates the code only when
    that module is enabled.
    """
    assert _fields_for("inventory.Item")["uom"].fieldtype == "data"
    for entity_key in (
        "inventory.Item",
        "inventory.Warehouse",
        "inventory.StockEntry",
        "inventory.StockEntryLine",
        "inventory.StockLedgerEntry",
        "inventory.Bin",
    ):
        for field in _fields_for(entity_key).values():
            options = json.loads(field.options) if field.options else {}
            target = options.get("target", "") if isinstance(options, dict) else ""
            assert not str(target).startswith("masterdata."), entity_key


def test_inventory_views_have_stable_ids() -> None:
    metadata = load_module_metadata("inventory", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "inventory.Item.form",
        "inventory.Item.list",
        "inventory.Warehouse.form",
        "inventory.Warehouse.list",
        "inventory.StockEntry.form",
        "inventory.StockEntry.list",
        "inventory.Bin.list",
        "inventory.StockLedgerEntry.list",
    }
    form = next(view for view in metadata.views if view.key == "inventory.StockEntry.form")
    assert form.entity_key == "inventory.StockEntry"
    assert form.view_type == "form"
    form_ids = _ids(json.loads(form.layout))
    for stable_id in ("tab_details", "sec_main", "f_entry_type", "f_posting_date", "f_lines"):
        assert stable_id in form_ids
    assert len(form_ids) == len(set(form_ids)), "view element ids must be unique"


def test_inventory_manifest_declares_feature_contract() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "inventory" / "module.yaml")
    assert manifest.name == "inventory"
    assert manifest.python_package == "erp_inventory"
    assert "inventory.stock" in manifest.provides_features
    assert manifest.api_prefix == "/api/v1/inventory"
    assert [(entry.feature, entry.fallback) for entry in manifest.uses] == [
        ("masterdata.uom", "skip")
    ]
    assert [entry.label for entry in manifest.navigation] == [
        "Items",
        "Warehouses",
        "Stock Entries",
        "Stock Balance",
        "Stock Ledger",
    ]
    assert {entry.entity for entry in manifest.navigation} == {
        "inventory.Item",
        "inventory.Warehouse",
        "inventory.StockEntry",
        "inventory.Bin",
        "inventory.StockLedgerEntry",
    }


async def test_uom_check_skips_without_the_masterdata_provider() -> None:
    """Issue #348: ``masterdata.uom`` absent from the build skips the check, no query."""
    from uuid import uuid4

    from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
    from erp_inventory import posting

    class _NoQueries:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"unexpected database call: {name}")

    registry = ServiceRegistry()
    registry.freeze()
    previous = get_service_registry()
    set_service_registry(registry)
    try:
        connection: Any = _NoQueries()
        await posting._validate_uom_codes(connection, tenant_id=uuid4(), lines=[])
    finally:
        set_service_registry(previous)
