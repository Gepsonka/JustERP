"""CRM Customer metadata loader tests (ARCHITECTURE.md §7.3, §7.4, issue #8).

Pure tests: no database needed. They pin the entity shape, the view
stable element ids, and the module manifest the YAML sync consumes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erp_core.metadata.sync import load_module_metadata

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


def test_crm_customer_entity_shape() -> None:
    metadata = load_module_metadata("crm", REPO_ROOT)
    assert [entity.key for entity in metadata.entities] == ["crm.Customer"]
    entity = metadata.entities[0]
    assert entity.table_name == "crm.customer"
    assert entity.label == "Customer"
    assert entity.is_submittable is False

    by_name = {item.fieldname: item for item in metadata.fields}
    assert set(by_name) == {"customer_name", "email", "phone", "status", "notes"}
    assert by_name["customer_name"].required is True
    assert by_name["customer_name"].in_list_view is True
    assert by_name["customer_name"].in_filter is True
    assert by_name["status"].in_list_view is True
    assert by_name["status"].in_filter is True


def test_crm_customer_view_stable_ids() -> None:
    metadata = load_module_metadata("crm", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "crm.Customer.form",
        "crm.Customer.list",
        "crm.Customer.kanban",
    }

    form = next(view for view in metadata.views if view.key == "crm.Customer.form")
    assert form.entity_key == "crm.Customer"
    assert form.view_type == "form"
    form_ids = _ids(json.loads(form.layout))
    for stable_id in (
        "tab_details",
        "sec_main",
        "f_customer_name",
        "f_email",
        "f_phone",
        "f_status",
        "sec_notes",
        "f_notes",
    ):
        assert stable_id in form_ids

    list_view = next(view for view in metadata.views if view.key == "crm.Customer.list")
    assert list_view.entity_key == "crm.Customer"
    assert list_view.view_type == "list"
    list_ids = _ids(json.loads(list_view.layout))
    for stable_id in ("tbl_customers", "c_customer_name", "c_email", "c_status"):
        assert stable_id in list_ids
