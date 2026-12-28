"""Configuration files and approval workflows (issue #424)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from erp_config_as_code.engine import apply_plan, plan_for_apply
from test_config_as_code_engine import env, parse_desired

pytestmark = pytest.mark.db

__all__ = ["env"]

ENTITY = "crm.Customer"


def _config(*, with_field: bool, **transition: Any) -> dict[str, Any]:
    workflow = {
        "workflow": "Approval",
        "states": [
            {"name": "New", "docstatus": 0, "read_only": ["x_budget"]},
            {"name": "Approved", "docstatus": 1},
        ],
        "transitions": [
            {"name": "Approve", "from": "New", "to": "Approved", "roles": ["Boss"], **transition}
        ],
    }
    items = [{"target": ENTITY, "kind": "workflow", "payload": workflow}]
    if with_field:
        field = {"name": "x_budget", "type": "data", "label": "Budget"}
        items.insert(0, {"target": ENTITY, "kind": "custom_field", "payload": field})
    return {"format_version": 1, "kinds": {"customizations": items}}


async def _apply(env: SimpleNamespace, tag: str, config: dict[str, Any]) -> tuple[Any, int]:
    tenant_id = await env.make_tenant(tag)
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=parse_desired(config), secrets={}
    )
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan, secrets={})
    stored = await env.owner.fetchval(
        "SELECT count(*) FROM meta.customization WHERE tenant_id = $1 AND kind = 'workflow'",
        tenant_id,
    )
    return report, stored


async def test_a_workflow_that_locks_a_custom_field_is_applied(env: SimpleNamespace) -> None:
    """It used to be skipped: the tenant then had no approvals."""
    report, stored = await _apply(env, "wf-ok", _config(with_field=True))
    assert report.ok, report.errors
    assert report.skipped == ()
    assert stored == 1


@pytest.mark.parametrize(
    ("config", "problem"),
    [
        (_config(with_field=False), "x_budget"),
        (_config(with_field=True, roles=[]), "roles"),
    ],
    ids=["unknown-field", "no-roles"],
)
async def test_an_invalid_workflow_fails_the_apply(
    env: SimpleNamespace, config: dict[str, Any], problem: str
) -> None:
    report, stored = await _apply(env, "wf-bad", config)
    assert not report.ok
    assert problem in str(report.errors)
    assert stored == 0


ORDER = "purchasing.PurchaseOrder"


def _shipped() -> dict[str, Any]:
    path = Path(__file__).parents[3] / (
        "modules/purchasing/metadata/workflows/purchase_order_approval.yaml"
    )
    workflow: dict[str, Any] = yaml.safe_load(path.read_text())
    return {key: workflow[key] for key in ("workflow", "states", "transitions")}


def _order_config(workflow: dict[str, Any]) -> dict[str, Any]:
    item = {"target": ORDER, "kind": "workflow", "payload": workflow}
    return {"format_version": 1, "kinds": {"customizations": [item]}}


async def test_a_file_from_before_a_module_step_still_applies(env: SimpleNamespace) -> None:
    """The copy lacks a step the module has: nothing in it is looser."""
    workflow = _shipped()
    workflow["transitions"] = [t for t in workflow["transitions"] if t["name"] != "Revise"]
    report, stored = await _apply(env, "wf-old", _order_config(workflow))
    assert report.ok, report.errors
    assert stored == 1


@pytest.mark.parametrize("loosen", ["roles", "edit_roles", "condition"])
async def test_a_file_looser_than_the_module_fails(env: SimpleNamespace, loosen: str) -> None:
    workflow = _shipped()
    if loosen == "edit_roles":
        next(s for s in workflow["states"] if s["name"] == "Pending Approval").pop("edit_roles")
    else:
        approve = next(t for t in workflow["transitions"] if t["name"] == "Approve")
        approve[loosen] = ["Purchase User"] if loosen == "roles" else "true"
    report, stored = await _apply(env, "wf-loose", _order_config(workflow))
    assert not report.ok
    assert stored == 0


@pytest.mark.parametrize("file_type", ["attachment", "image"])
async def test_a_file_field_on_a_row_fails_in_the_dry_run(
    env: SimpleNamespace, file_type: str
) -> None:
    """Applied, it made every order with such rows answer 400."""

    def config(target: str) -> dict[str, Any]:
        field = {"name": "x_scan", "type": file_type, "label": "Scan"}
        item = {"target": target, "kind": "custom_field", "payload": field}
        return {"format_version": 1, "kinds": {"customizations": [item]}}

    tenant_id = await env.make_tenant("row-file")
    desired = parse_desired(config("purchasing.PurchaseOrderLine"))
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=desired, secrets={})
    assert "files belong to a document, not to one of its rows" in str(plan.errors)
    assert not any(action.will_apply for action in plan.actions)

    # Also where the plan was made before the check was there.
    unchecked = replace(
        plan, errors=(), actions=tuple(replace(step, will_apply=True) for step in plan.actions)
    )
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=unchecked, secrets={})
    assert "files belong to a document" in str(report.errors)

    report, _stored = await _apply(env, "file-ok", config(ORDER))
    assert report.ok, report.errors


@pytest.mark.parametrize("name", ["idx", "parent_id", "parent_field", "parenttype"])
async def test_a_name_a_row_takes_for_itself_fails_in_the_dry_run(
    env: SimpleNamespace, name: str
) -> None:
    """Applied, no order could be made any more (`idx`, `parent_id`, `parent_field`)."""

    def config(target: str) -> dict[str, Any]:
        field = {"name": name, "type": "data", "label": "Taken"}
        item = {"target": target, "kind": "custom_field", "payload": field}
        return {"format_version": 1, "kinds": {"customizations": [item]}}

    tenant_id = await env.make_tenant("row-name")
    desired = parse_desired(config("purchasing.PurchaseOrderLine"))
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=desired, secrets={})
    assert "is reserved on a row type" in str(plan.errors)
    assert not any(action.will_apply for action in plan.actions)

    # Also where the plan was made before the check was there.
    unchecked = replace(
        plan, errors=(), actions=tuple(replace(step, will_apply=True) for step in plan.actions)
    )
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=unchecked, secrets={})
    assert "is reserved on a row type" in str(report.errors)

    # A document has no such column.
    report, _stored = await _apply(env, "name-ok", config(ORDER))
    assert report.ok, report.errors
