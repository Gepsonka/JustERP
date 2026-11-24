"""Accounting metadata contract tests (issue #59).

Pure tests: no database needed. They pin the entity shapes (including
the ledger block, the tree block and the child table), the stable view
element ids, and the module manifest the YAML sync consumes.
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
    metadata = load_module_metadata("accounting", REPO_ROOT)
    entity = next(item for item in metadata.entities if item.key == entity_key)
    return json.loads(entity.definition)


def test_accounting_entity_shapes() -> None:
    metadata = load_module_metadata("accounting", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "accounting.Account",
        "accounting.AccountBalance",
        "accounting.FiscalPeriod",
        "accounting.FiscalYear",
        "accounting.GLEntry",
        "accounting.JournalEntry",
        "accounting.JournalEntryLine",
    ]
    ledger = _definition("accounting.GLEntry")["ledger"]
    assert ledger["dimensions"] == ["account"]
    assert ledger["amounts"] == ["debit", "credit"]
    assert ledger.get("allow_negative", False) is False
    tree = _definition("accounting.Account")["tree"]
    assert tree["parent"] == "parent_account"
    assert tree["max_depth"] == 10
    child = next(item for item in metadata.entities if item.key == "accounting.JournalEntryLine")
    assert child.is_child is True
    journal = _definition("accounting.JournalEntry")
    assert journal.get("submittable", False) is True


def test_accounting_manifest() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "accounting" / "module.yaml")
    assert manifest.name == "accounting"
    assert manifest.api_prefix == "/api/v1/accounting"
    assert "accounting.posting" in manifest.provides_features
    assert "accounting.trial_balance" in manifest.provides_features
    assert "accounting.statements" in manifest.provides_features
    used = {use.feature for use in manifest.uses}
    assert "masterdata.currency" in used
    assert "invoicing.invoices" in used
    assert "Account" in manifest.provides_entities
    assert "GLEntry" in manifest.provides_entities


def test_accounting_view_ids_stable() -> None:
    metadata = load_module_metadata("accounting", REPO_ROOT)
    views = {view.key: view for view in metadata.views}
    assert "accounting.Account.form" in views
    assert "accounting.JournalEntry.form" in views
    form_ids = _ids(json.loads(views["accounting.JournalEntry.form"].layout))
    assert "f_posting_date" in form_ids
    assert "f_lines" in form_ids
