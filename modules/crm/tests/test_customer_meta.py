"""CRM metadata loader tests (ARCHITECTURE.md §7.3, §7.4, issues #8, #47).

Pure tests: no database needed. They pin the entity shape, the view
stable element ids, and the module manifest the YAML sync consumes.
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
    metadata = load_module_metadata("crm", REPO_ROOT)
    return {item.fieldname: item for item in metadata.fields if item.entity_key == entity_key}


def test_crm_entity_shapes() -> None:
    metadata = load_module_metadata("crm", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "crm.Address",
        "crm.Contact",
        "crm.Customer",
        "crm.Lead",
        "crm.Opportunity",
    ]
    by_key = {entity.key: entity for entity in metadata.entities}
    assert by_key["crm.Customer"].table_name == "crm.customer"
    assert by_key["crm.Customer"].label == "Customer"
    assert by_key["crm.Contact"].table_name == "crm.contact"
    assert by_key["crm.Address"].table_name == "crm.address"
    assert by_key["crm.Lead"].table_name == "crm.lead"
    assert by_key["crm.Opportunity"].table_name == "crm.opportunity"
    for entity in metadata.entities:
        assert entity.is_submittable is False

    customer = _fields_for("crm.Customer")
    assert set(customer) == {
        "customer_name",
        "kind",
        "email",
        "phone",
        "tax_id",
        "website",
        "industry",
        "status",
        "tags",
        "notes",
    }
    assert customer["customer_name"].required is True
    assert customer["customer_name"].in_list_view is True
    assert customer["customer_name"].in_filter is True
    assert customer["status"].in_list_view is True
    assert customer["status"].in_filter is True

    contact = _fields_for("crm.Contact")
    assert contact["contact_name"].required is True
    assert contact["customer"].required is True
    assert contact["customer"].fieldtype == "link"

    address = _fields_for("crm.Address")
    assert address["address_line1"].required is True
    assert address["customer"].fieldtype == "link"
    assert address["contact"].fieldtype == "link"

    lead = _fields_for("crm.Lead")
    assert lead["lead_name"].required is True
    assert lead["status"].fieldtype == "select"
    assert lead["converted_opportunity"].fieldtype == "link"

    opportunity = _fields_for("crm.Opportunity")
    assert opportunity["opportunity_name"].required is True
    assert opportunity["customer"].required is True
    assert opportunity["stage"].fieldtype == "select"


def test_crm_view_stable_ids() -> None:
    metadata = load_module_metadata("crm", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "crm.Customer.form",
        "crm.Customer.list",
        "crm.Customer.kanban",
        "crm.Contact.form",
        "crm.Contact.list",
        "crm.Address.form",
        "crm.Address.list",
        "crm.Lead.form",
        "crm.Lead.list",
        "crm.Lead.kanban",
        "crm.Opportunity.form",
        "crm.Opportunity.list",
        "crm.Opportunity.kanban",
    }

    form = next(view for view in metadata.views if view.key == "crm.Customer.form")
    assert form.entity_key == "crm.Customer"
    assert form.view_type == "form"
    form_ids = _ids(json.loads(form.layout))
    for stable_id in (
        # The 0.2.0 ids are kept; the promotion only appends new ones.
        "tab_details",
        "sec_main",
        "f_customer_name",
        "f_email",
        "f_phone",
        "f_status",
        "sec_notes",
        "f_notes",
        "f_kind",
        "f_tax_id",
        "f_website",
        "f_industry",
        "f_tags",
    ):
        assert stable_id in form_ids

    list_view = next(view for view in metadata.views if view.key == "crm.Customer.list")
    assert list_view.entity_key == "crm.Customer"
    assert list_view.view_type == "list"
    list_ids = _ids(json.loads(list_view.layout))
    for stable_id in ("tbl_customers", "c_customer_name", "c_email", "c_status"):
        assert stable_id in list_ids

    lead_kanban = next(view for view in metadata.views if view.key == "crm.Lead.kanban")
    assert lead_kanban.entity_key == "crm.Lead"
    assert lead_kanban.view_type == "kanban"
    assert "kb_leads" in _ids(json.loads(lead_kanban.layout))

    opportunity_kanban = next(
        view for view in metadata.views if view.key == "crm.Opportunity.kanban"
    )
    assert opportunity_kanban.entity_key == "crm.Opportunity"
    assert opportunity_kanban.view_type == "kanban"
    assert "kb_opportunities" in _ids(json.loads(opportunity_kanban.layout))


def test_crm_manifest_declares_feature_and_navigation() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "crm" / "module.yaml")
    assert manifest.name == "crm"
    assert "crm.lead_conversion" in manifest.provides_features
    assert manifest.frontend_package == "@justerp/module-crm"
    entities = [entry.entity for entry in manifest.navigation]
    assert entities == [
        "crm.Customer",
        "crm.Contact",
        "crm.Lead",
        "crm.Opportunity",
    ]


def test_every_name_of_a_person_is_personal() -> None:
    """A converted lead gives its opportunity the name of the person as title."""
    for entity, field in (
        ("crm.Lead", "lead_name"),
        ("crm.Customer", "customer_name"),
        ("crm.Contact", "contact_name"),
        ("crm.Opportunity", "opportunity_name"),
    ):
        assert _fields_for(entity)[field].personal_data, entity
