"""Configuration files and approval workflows (issue #424)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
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
