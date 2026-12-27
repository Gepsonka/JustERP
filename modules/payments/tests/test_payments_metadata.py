"""Payments metadata contract tests (issue #61)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _definition(entity_key: str) -> dict[str, Any]:
    metadata = load_module_metadata("payments", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def _ids(nodes: list[Any]) -> list[str]:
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


def test_payments_entity_shapes() -> None:
    metadata = load_module_metadata("payments", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "payments.BankAccount",
        "payments.BankStatement",
        "payments.BankStatementLine",
        "payments.PaymentAllocation",
        "payments.PaymentEntry",
        "payments.PaymentSettings",
    ]
    entry = _definition("payments.PaymentEntry")
    assert entry.get("submittable", False) is True
    fields = {item["name"]: item for item in entry["fields"]}
    assert fields["payment_type"]["options"]["choices"] == ["Receive", "Pay"]
    assert fields["status"]["allow_on_submit"] is True
    assert fields["status"]["read_only"] is True
    assert fields["unallocated_amount"]["read_only"] is True
    assert fields["allocations"]["type"] == "table"
    child = _definition("payments.PaymentAllocation")
    child_fields = {item["name"]: item for item in child["fields"]}
    assert child_fields["invoice_type"]["options"]["choices"] == [
        "Sales Invoice",
        "Purchase Invoice",
    ]
    assert child_fields["allocated_amount"]["type"] == "currency"
    settings = _definition("payments.PaymentSettings")
    assert settings.get("singleton", False) is True
    assert {item["name"] for item in settings["fields"]} == {
        "advance_account",
        "exchange_gain_loss_account",
    }
    line = _definition("payments.BankStatementLine")
    line_fields = {item["name"]: item for item in line["fields"]}
    assert line_fields["status"]["read_only"] is True
    assert line_fields["payment_entry"]["read_only"] is True


def test_payments_views_keep_stable_element_ids() -> None:
    metadata = load_module_metadata("payments", REPO_ROOT)
    views = {view.key: view for view in metadata.views}
    assert set(views) == {
        "payments.PaymentEntry.form",
        "payments.PaymentEntry.list",
        "payments.PaymentSettings.form",
        "payments.BankAccount.form",
        "payments.BankAccount.list",
        "payments.BankStatement.form",
        "payments.BankStatement.list",
        "payments.BankStatementLine.form",
        "payments.BankStatementLine.list",
    }
    form_ids = _ids(json.loads(views["payments.PaymentEntry.form"].layout))
    assert {"tab_details", "sec_main", "sec_allocations", "f_allocations"} <= set(form_ids)
    list_ids = _ids(json.loads(views["payments.PaymentEntry.list"].layout))
    assert {"tbl_payment_entries", "c_party", "c_status", "c_amount"} <= set(list_ids)
    line_ids = _ids(json.loads(views["payments.BankStatementLine.list"].layout))
    assert {"tbl_bank_statement_lines", "c_amount", "c_status"} <= set(line_ids)


def test_payments_manifest() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "payments" / "module.yaml")
    assert manifest.name == "payments"
    assert manifest.api_prefix == "/api/v1/payments"
    dependencies = {entry.split()[0] for entry in manifest.depends}
    assert {"accounting", "invoicing"} <= dependencies
    assert {"payments.entries", "payments.reconciliation"} <= set(manifest.provides_features)
    assert {"masterdata.currency", "printing.formats"} <= {use.feature for use in manifest.uses}
    assert {
        "PaymentEntry",
        "PaymentAllocation",
        "PaymentSettings",
        "BankAccount",
        "BankStatement",
        "BankStatementLine",
    } <= set(manifest.provides_entities)
    navigation = {entry.label for entry in manifest.navigation}
    assert {"Payment Entries", "Bank Reconciliation"} <= navigation


def test_payments_catalog_keys_use_the_module_namespace() -> None:
    catalog = json.loads(
        (
            REPO_ROOT / "modules" / "payments" / "src" / "erp_payments" / "i18n" / "en.json"
        ).read_text()
    )
    keys = {key for key in catalog if not key.startswith("_")}
    assert keys
    assert all(key.startswith("payments.") for key in keys)
