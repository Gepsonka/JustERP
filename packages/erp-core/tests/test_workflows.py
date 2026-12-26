"""Workflow definition validation, conditions and ceiling (issue #44, §16)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from erp_core import errors
from erp_core.metadata.sync import MetadataValidationError, load_module_metadata
from erp_core.metadata.workflows import (
    check_tenant_workflow,
    check_workflow_ceiling,
    evaluate_transition_condition,
    find_available_transitions,
    first_state_with,
    normalize_workflow,
    offered_steps,
    place_in_workflow,
    step_label,
    transitions_from,
)


def _base() -> dict[str, Any]:
    return {
        "workflow": "PO Approval",
        "entity": "test.PO",
        "states": [
            {"name": "Draft", "docstatus": 0, "edit_roles": ["Purchase User"]},
            {"name": "Pending Approval", "docstatus": 0, "edit_roles": []},
            {"name": "Approved", "docstatus": 1, "style": "success"},
            {"name": "Rejected", "docstatus": 0, "edit_roles": ["Purchase User"]},
            {"name": "Cancelled", "docstatus": 2, "style": "danger"},
        ],
        "transitions": [
            {
                "name": "Submit for Approval",
                "from": "Draft",
                "to": "Pending Approval",
                "roles": ["Purchase User"],
            },
            {
                "name": "Approve",
                "from": "Pending Approval",
                "to": "Approved",
                "roles": ["Purchase Manager", "Tenant Admin"],
                "condition": "doc.grand_total <= 100000",
            },
            {
                "name": "Approve (Director)",
                "from": "Pending Approval",
                "to": "Approved",
                "roles": ["Director"],
                "condition": "doc.grand_total > 100000",
            },
            {
                "name": "Reject",
                "from": "Pending Approval",
                "to": "Rejected",
                "roles": ["Purchase Manager", "Director"],
                "require_comment": True,
            },
            {
                "name": "Cancel",
                "from": "Approved",
                "to": "Cancelled",
                "roles": ["Purchase Manager"],
            },
        ],
    }


def test_normalize_accepts_purchase_order_example() -> None:
    workflow = normalize_workflow(_base(), source="test")
    assert workflow["initial_state"] == "Draft"
    assert workflow["entity"] == "test.PO"
    assert [s["name"] for s in workflow["states"]] == [
        "Draft",
        "Pending Approval",
        "Approved",
        "Rejected",
        "Cancelled",
    ]


def test_rejects_unknown_state() -> None:
    payload = _base()
    payload["transitions"] = [
        {"name": "Go", "from": "Draft", "to": "Missing", "roles": ["Purchase User"]}
    ]
    with pytest.raises(errors.ValidationError, match="unknown 'to' state"):
        normalize_workflow(payload, source="test")


def test_rejects_duplicate_transition_names() -> None:
    payload = _base()
    payload["transitions"].append(
        {
            "name": "Approve",
            "from": "Pending Approval",
            "to": "Rejected",
            "roles": ["Purchase Manager"],
        }
    )
    with pytest.raises(errors.ValidationError, match="duplicate transition"):
        normalize_workflow(payload, source="test")


def test_rejects_unreachable_state() -> None:
    payload = _base()
    payload["states"].append({"name": "Limbo", "docstatus": 0})
    with pytest.raises(errors.ValidationError, match="unreachable"):
        normalize_workflow(payload, source="test")


def test_rejects_forbidden_docstatus_move() -> None:
    payload = _base()
    payload["transitions"].append(
        {"name": "Nuke", "from": "Draft", "to": "Cancelled", "roles": ["Director"]}
    )
    with pytest.raises(errors.ValidationError, match="submit/cancel semantics forbid"):
        normalize_workflow(payload, source="test")


def test_rejects_non_draft_initial_state() -> None:
    payload = _base()
    payload["states"][0] = {"name": "Draft", "docstatus": 1}
    with pytest.raises(errors.ValidationError, match="must be a draft"):
        normalize_workflow(payload, source="test")


def test_rejects_bad_condition() -> None:
    payload = _base()
    payload["transitions"][1] = {
        "name": "Approve",
        "from": "Pending Approval",
        "to": "Approved",
        "roles": ["Purchase Manager"],
        "condition": "doc.grand_total <>> 1",
    }
    with pytest.raises(errors.ValidationError, match="invalid condition"):
        normalize_workflow(payload, source="test")


def test_available_transitions_filter_roles_and_conditions() -> None:
    workflow = normalize_workflow(_base(), source="test")
    doc = {"grand_total": 50, "workflow_state": "Pending Approval"}
    available = find_available_transitions(workflow, doc=doc, roles=["Purchase Manager"])
    assert [t["name"] for t in available] == ["Approve", "Reject"]
    big = find_available_transitions(
        workflow,
        doc={"grand_total": 250_000, "workflow_state": "Pending Approval"},
        roles=["Director"],
    )
    assert [t["name"] for t in big] == ["Approve (Director)", "Reject"]
    above = find_available_transitions(
        workflow,
        doc={"grand_total": 250_000, "workflow_state": "Pending Approval"},
        roles=["Purchase Manager"],
    )
    assert [t["name"] for t in above] == ["Reject"]


def test_condition_evaluation_uses_doc_user_today() -> None:
    assert evaluate_transition_condition(None, doc={}) is True
    assert evaluate_transition_condition("doc.total > 100", doc={"total": 150}) is True
    assert evaluate_transition_condition("doc.total > 100", doc={"total": 50}) is False
    assert evaluate_transition_condition("user.roles = 'x'", doc={}, user={"roles": "x"}) is False


def _ceiling(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Check a changed copy of the module's workflow; returns the copy."""
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    change(payload)
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")
    return tenant


def _state(payload: dict[str, Any], name: str) -> dict[str, Any]:
    return next(state for state in payload["states"] if state["name"] == name)


def test_a_copy_without_a_module_step_is_not_looser() -> None:
    """A module version that adds a step must not stop the tenants with a copy (#424)."""

    def drop_reject(payload: dict[str, Any]) -> None:
        payload["states"] = [s for s in payload["states"] if s["name"] != "Rejected"]
        payload["transitions"] = [t for t in payload["transitions"] if t["name"] != "Reject"]

    tenant = _ceiling(drop_reject)
    offered = offered_steps(normalize_workflow(_base(), source="base"), tenant)
    assert [step_label(step) for step in offered] == ["Reject: Pending Approval → Rejected"]
    assert offered_steps(None, tenant) == []


def test_a_copy_without_the_cancelled_state_is_looser() -> None:
    """The plain cancel right would do then, whatever roles the module asks for."""

    def drop_cancel(payload: dict[str, Any]) -> None:
        payload["states"] = [s for s in payload["states"] if s["name"] != "Cancelled"]
        payload["transitions"] = [t for t in payload["transitions"] if t["name"] != "Cancel"]

    with pytest.raises(errors.ValidationError, match="cancelled state"):
        _ceiling(drop_cancel)


@pytest.mark.parametrize("roles", [None, ["Purchase User"]])
def test_a_state_may_not_open_to_more_editors(roles: list[str] | None) -> None:
    with pytest.raises(errors.ValidationError, match="edited only by nobody"):
        _ceiling(lambda payload: _state(payload, "Pending Approval").update(edit_roles=roles))


def test_edit_rights_may_narrow() -> None:
    _ceiling(lambda payload: _state(payload, "Draft").update(edit_roles=[], read_only=["supplier"]))
    # The module leaves Approved to the document rules: any list is narrower.
    _ceiling(lambda payload: _state(payload, "Approved").update(edit_roles=["Boss"]))


def test_a_module_lock_stays() -> None:
    base, tenant = _base(), _base()
    _state(base, "Draft")["read_only"] = ["supplier", "currency"]
    _state(tenant, "Draft")["read_only"] = ["currency", "notes"]
    with pytest.raises(errors.ValidationError, match="lock on supplier"):
        check_workflow_ceiling(
            normalize_workflow(base, source="b"), normalize_workflow(tenant, source="t"), source="t"
        )


def _hold(payload: dict[str, Any], **state: Any) -> None:
    payload["states"].append({"name": "On Hold", "docstatus": 0, **state})
    for name, start, end in (
        ("Hold", "Pending Approval", "On Hold"),
        ("Resume", "On Hold", "Pending Approval"),
    ):
        payload["transitions"].append(
            {"name": name, "from": start, "to": end, "roles": ["Purchase Manager"]}
        )


def test_a_side_state_is_no_way_around_the_edit_rights() -> None:
    _ceiling(lambda payload: _hold(payload, edit_roles=[]))
    with pytest.raises(errors.ValidationError, match="'On Hold' may be edited only by nobody"):
        _ceiling(_hold)


def test_documents_start_where_the_module_starts_them() -> None:
    """A later first state would skip the steps before it."""
    revise = {"name": "Revise", "from": "Rejected", "to": "Draft", "roles": ["Purchase User"]}
    base = _base()
    base["transitions"].append(revise)

    def check(first: str, **hold: Any) -> None:
        payload = _base()
        payload["transitions"].append(dict(revise))
        if hold:
            _hold(payload, **hold)
        payload["states"].sort(key=lambda state: state["name"] != first)
        check_workflow_ceiling(
            normalize_workflow(base, source="b"),
            normalize_workflow(payload, source="t"),
            source="t",
        )

    check("Draft")
    with pytest.raises(errors.ValidationError, match="must start in the module state 'Draft'"):
        check("Pending Approval")
    with pytest.raises(errors.ValidationError, match="must start in the module state 'Draft'"):
        check("On Hold", edit_roles=[])


def test_ceiling_allows_narrowing_roles() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve":
            transition["roles"] = ["Purchase Manager"]
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_widening_roles() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve":
            transition["roles"] = ["Purchase Manager", "Tenant Admin", "Director"]
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="never widen"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_empty_roles() -> None:
    base = normalize_workflow(_base(), source="base")
    tenant = normalize_workflow(_base(), source="tenant")
    for transition in tenant["transitions"]:
        if transition["name"] == "Approve":
            transition["roles"] = []
    with pytest.raises(errors.ValidationError, match="no roles"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_allows_adding_require_comment() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve":
            transition["require_comment"] = True
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_dropping_require_comment() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Reject":
            transition["require_comment"] = False
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="require_comment"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_allows_adding_condition_where_module_has_none() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Reject":
            transition["condition"] = "doc.grand_total > 10"
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_allows_and_tightening_condition() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve (Director)":
            transition["condition"] = "(doc.grand_total > 100000) and (doc.department == 'Sales')"
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_replacing_condition() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve (Director)":
            transition["condition"] = "doc.grand_total > 1"
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="may not replace the condition"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_names_every_problem_and_the_condition_to_keep() -> None:
    """An administrator corrects the copy from the message alone, in one go."""
    base = normalize_workflow(_base(), source="base")
    kept = {item["name"]: item["condition"] for item in base["transitions"] if item["condition"]}
    assert len(kept) == 2
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] in kept:
            transition["condition"] = "doc.grand_total > 1"
    _state(payload, "Pending Approval")["edit_roles"] = ["Boss"]
    with pytest.raises(errors.ValidationError) as refused:
        check_workflow_ceiling(base, normalize_workflow(payload, source="t"), source="t")
    message = str(refused.value)
    for name, condition in kept.items():
        assert f"condition of transition {name!r}: keep {condition!r}" in message
        assert f"({condition}) and (<your condition>)" in message
    assert "'Pending Approval' may be edited only by nobody" in message
    assert [item["field"] for item in refused.value.field_errors] == [
        "states",
        "workflow",
        "workflow",
    ]


def test_ceiling_rejects_dropping_condition() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    for transition in payload["transitions"]:
        if transition["name"] == "Approve (Director)":
            transition.pop("condition")
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="may not remove the condition"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_direct_transition_between_module_states() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    payload["transitions"].append(
        {
            "name": "Fast track",
            "from": "Draft",
            "to": "Approved",
            "roles": ["Director"],
        }
    )
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="between module states"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_accepts_side_state_loop() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    payload["states"].append({"name": "On Hold", "docstatus": 0, "edit_roles": []})
    payload["transitions"].append(
        {
            "name": "Hold",
            "from": "Pending Approval",
            "to": "On Hold",
            "roles": ["Purchase Manager"],
        }
    )
    payload["transitions"].append(
        {
            "name": "Resume",
            "from": "On Hold",
            "to": "Pending Approval",
            "roles": ["Purchase Manager"],
        }
    )
    tenant = normalize_workflow(payload, source="t")
    check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_bypass_through_side_state() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    payload["states"].append({"name": "On Hold", "docstatus": 0})
    payload["transitions"].append(
        {
            "name": "Hold",
            "from": "Pending Approval",
            "to": "On Hold",
            "roles": ["Purchase Manager"],
        }
    )
    payload["transitions"].append(
        {
            "name": "Sneak through",
            "from": "On Hold",
            "to": "Approved",
            "roles": ["Purchase Manager"],
        }
    )
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="exactly one module state"):
        check_workflow_ceiling(base, tenant, source="t")


def test_ceiling_rejects_side_state_docstatus_mismatch() -> None:
    base = normalize_workflow(_base(), source="base")
    payload = _base()
    payload["states"].append({"name": "On Hold", "docstatus": 1})
    payload["transitions"].append(
        {
            "name": "Hold",
            "from": "Pending Approval",
            "to": "On Hold",
            "roles": ["Purchase Manager"],
        }
    )
    tenant = normalize_workflow(payload, source="t")
    with pytest.raises(errors.ValidationError, match="must share the docstatus"):
        check_workflow_ceiling(base, tenant, source="t")


def test_on_success_accepts_valid_names() -> None:
    payload = _base()
    payload["transitions"][1] = {
        **payload["transitions"][1],
        "on_success": "review.requested",
    }
    workflow = normalize_workflow(payload, source="test")
    assert workflow["transitions"][1]["on_success"] == "review.requested"


@pytest.mark.parametrize(
    "name",
    [
        "deleted",
        "submitted",
        "created",
        "updated",
        "cancelled",
        "workflow.escalated",
        "workflow",
        "Approved",
        "has space",
        "x" * 65,
    ],
)
def test_on_success_rejects_reserved_and_malformed_names(name: str) -> None:
    payload = _base()
    payload["transitions"][1] = {**payload["transitions"][1], "on_success": name}
    with pytest.raises(errors.ValidationError, match="on_success"):
        normalize_workflow(payload, source="test")


@pytest.mark.parametrize("name", ["submit", "cancel", "amend"])
def test_rejects_transitions_named_like_a_document_action(name: str) -> None:
    """They share the URL, so the transition could never run (issue #410)."""
    payload = _base()
    payload["transitions"][0]["name"] = name
    with pytest.raises(errors.ValidationError, match="reserved"):
        normalize_workflow(payload, source="test")


@pytest.mark.parametrize(
    ("docstatus", "stored", "place"),
    [
        (0, "Pending Approval", "Pending Approval"),
        (0, None, "Draft"),
        (0, "Gone", "Draft"),
        (0, "Approved", "Draft"),
        (1, "Approved", "Approved"),
        (1, None, None),
        (1, "Draft", None),
        (2, "Cancelled", "Cancelled"),
        (2, "Approved", None),
    ],
)
def test_place_needs_a_state_with_the_documents_docstatus(
    docstatus: int, stored: str | None, place: str | None
) -> None:
    workflow = normalize_workflow(_base(), source="test")
    assert place_in_workflow(workflow, docstatus=docstatus, stored=stored) == place


def test_a_submitted_document_without_a_place_can_only_cancel() -> None:
    payload = _base()
    payload["transitions"].append(
        {"name": "Void", "from": "Approved", "to": "Cancelled", "roles": ["Director"]}
    )
    workflow = normalize_workflow(payload, source="test")

    def names(docstatus: int, stored: str | None) -> list[str]:
        found = transitions_from(workflow, docstatus=docstatus, stored=stored)
        return [item["name"] for item in found if item["name"] != "Cancel"]

    assert names(1, "Draft") == ["Void"]
    assert names(2, None) == []
    assert names(0, "Gone") == ["Submit for Approval"]


def test_first_state_with_takes_the_listed_order() -> None:
    payload = _base()
    workflow = normalize_workflow(payload, source="test")
    assert [first_state_with(workflow, value) for value in (0, 1, 2)] == [
        "Draft",
        "Approved",
        "Cancelled",
    ]


def test_rejects_a_slash_in_a_transition_name() -> None:
    """The name is one segment of the action's URL, so it could never run (issue #410)."""
    payload = _base()
    payload["transitions"][0]["name"] = "Check/Post"
    with pytest.raises(errors.ValidationError, match="must not contain '/'"):
        normalize_workflow(payload, source="test")


def _drafts_only() -> dict[str, Any]:
    return {
        "workflow": "Triage",
        "states": [{"name": "New", "docstatus": 0}, {"name": "Checked", "docstatus": 0}],
        "transitions": [{"name": "Check", "from": "New", "to": "Checked", "roles": ["Boss"]}],
    }


def test_a_submittable_entity_needs_a_submitted_state() -> None:
    """Without one, no document of it could ever be submitted (#424)."""

    def check(workflow: dict[str, Any], *, submittable: bool) -> dict[str, Any]:
        return check_tenant_workflow(
            workflow,
            entity_key="test.PO",
            base=None,
            field_names=set(),
            submittable=submittable,
            source="test",
        )

    with pytest.raises(errors.ValidationError, match="no state is a submitted one") as refused:
        check(_drafts_only(), submittable=True)
    assert refused.value.field_errors[0]["field"] == "states"
    assert check(_drafts_only(), submittable=False)["initial_state"] == "New"
    assert check(_base(), submittable=True)["initial_state"] == "Draft"


def test_module_metadata_with_such_a_workflow_is_refused(tmp_path: Path) -> None:
    (tmp_path / "schemas").symlink_to(Path(__file__).parents[3] / "schemas")
    metadata = tmp_path / "modules" / "scratch" / "metadata"
    (metadata / "entities").mkdir(parents=True)
    (metadata / "workflows").mkdir()
    (metadata.parent / "module.yaml").write_text("name: scratch\nversion: 0.1.0\n")
    entity = {
        "entity": "Note",
        "module": "scratch",
        "table": "scratch.note",
        "label": "Note",
        "submittable": True,
        "fields": [{"name": "title", "type": "data", "label": "Title"}],
    }
    (metadata / "workflows" / "note.yaml").write_text(
        json.dumps({"entity": "scratch.Note", "state_field": "workflow_state", **_drafts_only()})
    )
    (metadata / "entities" / "note.yaml").write_text(json.dumps(entity))
    with pytest.raises(MetadataValidationError, match="no state is a submitted one"):
        load_module_metadata("scratch", repo_root=tmp_path)
    (metadata / "entities" / "note.yaml").write_text(json.dumps({**entity, "submittable": False}))
    assert len(load_module_metadata("scratch", repo_root=tmp_path).workflows) == 1
