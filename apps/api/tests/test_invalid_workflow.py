"""A tenant's own workflow that became invalid blocks its documents (issue #424).

The module's workflow is switched off, so without the tenant's own one
``t99.Widget`` has no approvals at all: whatever drops the tenant's workflow
opens the plain submit. The tenant's workflow locks one of its custom fields.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from erp_core import errors, sdk
from erp_core.data import update
from erp_core.kernel._workflow_moves import WorkflowMoveError
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.metadata.customizations import (
    WORKFLOW_INVALID_EVENT,
    WORKFLOW_STEPS_EVENT,
    announce_new_steps,
    load_module_steps,
    refresh_orphan_flags,
)
from fastapi import FastAPI
from test_workflow import WIDGET, WORKFLOW, _app_for, _create_widget, _request, _transition, members
from test_workflow_routes import (
    RESOURCE,
    TABLE,
    _admin,
    _boss,
    _close_engine_pool,
    _engine,
    _place,
    _set_workflow,
    _stored,
    shop,
)

pytestmark = pytest.mark.db

__all__ = ["_close_engine_pool", "members", "shop"]

META = f"/api/v1/meta/{WIDGET}"
FIELD = "x_budget_code"
INVALID = "approval workflow is invalid"


def _own_workflow(**state: Any) -> dict[str, Any]:
    """The widget workflow with one more lock on the state everything starts in."""
    workflow = copy.deepcopy(WORKFLOW)
    del workflow["entity"]
    workflow["states"][0]["read_only"] = [FIELD]
    workflow["states"][0].update(state)
    return workflow


@pytest_asyncio.fixture
async def approvals(shop: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The tenant's own workflow, locking its custom field; the module ships none."""
    await _set_workflow(None)
    boss = _boss(shop)
    field = {"name": FIELD, "type": "data", "label": "Budget code"}
    created = await _request(boss, "POST", f"{META}/custom-fields", json=field)
    assert created.status_code == 201, created.text
    saved = await _request(boss, "PUT", f"{META}/workflow", json=_own_workflow())
    assert saved.status_code == 200, saved.text
    assert saved.json()["orphan_reason"] is None
    try:
        yield shop
    finally:
        async with _admin() as admin:
            await admin.execute(
                "DELETE FROM meta.customization WHERE tenant_id = $1", shop["tenant_id"]
            )


async def _upgrade() -> dict[str, list[dict[str, Any]]]:
    """What ``erp modules upgrade`` does to customizations after its sync."""
    async with _admin() as admin:
        report = await refresh_orphan_flags(admin)
    invalidate_all_cached()
    return report


async def _drop_field(shop: dict[str, Any]) -> None:
    """Take the locked field away behind the API's back."""
    async with _admin() as admin:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'custom_field'",
            shop["tenant_id"],
        )
    invalidate_all_cached()


async def _store_workflow(shop: dict[str, Any], payload: dict[str, Any]) -> None:
    async with _admin() as admin:
        await admin.execute(
            "UPDATE meta.customization SET payload = $2::jsonb, updated_at = now()"
            " WHERE tenant_id = $1 AND kind = 'workflow'",
            shop["tenant_id"],
            json.dumps(payload),
        )
    invalidate_all_cached()


def _of(report: dict[str, list[dict[str, Any]]], shop: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in report["orphaned"] if row["tenant_id"] == str(shop["tenant_id"])]


async def test_an_upgrade_keeps_a_workflow_that_locks_a_custom_field(
    approvals: dict[str, Any],
) -> None:
    """The reported hole: any upgrade switched these approvals off."""
    assert _of(await _upgrade(), approvals) == []
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    assert draft["workflow_state"] == "Draft"
    refused = await _request(
        boss, "POST", f"{RESOURCE}/{draft['id']}/actions/submit", json={"version": 1}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["workflow_actions"] == ["Submit for Approval"]
    moved = await _transition(boss, draft["id"], "Submit for Approval", draft["version"])
    assert moved.status_code == 200, moved.text


async def _submit(app: FastAPI, shop: dict[str, Any], doc: dict[str, Any]) -> Any:
    return await _transition(app, doc["id"], "submit", doc["version"])


async def _transit(app: FastAPI, shop: dict[str, Any], doc: dict[str, Any]) -> Any:
    return await _transition(app, doc["id"], "Submit for Approval", doc["version"])


async def _cancel(app: FastAPI, shop: dict[str, Any], doc: dict[str, Any]) -> Any:
    await _place(shop, doc["id"], 1, "Approved")
    return await _transition(app, doc["id"], "cancel", doc["version"])


ROUTES: list[Callable[..., Awaitable[Any]]] = [_submit, _transit, _cancel]


@pytest.mark.parametrize("upgraded", [False, True], ids=["before-upgrade", "after-upgrade"])
@pytest.mark.parametrize("route", ROUTES, ids=lambda route: route.__name__)
async def test_every_move_is_refused_while_the_workflow_is_invalid(
    approvals: dict[str, Any], route: Callable[..., Awaitable[Any]], upgraded: bool
) -> None:
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    await _drop_field(approvals)
    if upgraded:
        [flagged] = _of(await _upgrade(), approvals)
        assert flagged["kind"] == "workflow"
        assert FIELD in flagged["reason"]
    refused = await route(boss, approvals, draft)
    assert refused.status_code == 400, refused.text
    assert INVALID in refused.json()["detail"]
    assert FIELD in refused.json()["detail"]
    assert "An administrator can fix" in refused.json()["detail"]
    assert (await _stored(draft["id"]))[0] == (1 if route is _cancel else 0)


async def test_module_code_cannot_move_a_document_either(approvals: dict[str, Any]) -> None:
    draft = await _create_widget(_boss(approvals), status="Active")
    await _drop_field(approvals)
    await _upgrade()
    with pytest.raises(errors.ValidationError, match="workflow is invalid"):
        async with _engine(approvals) as engine:
            await sdk.submit_document(engine, WIDGET, UUID(draft["id"]), {"version": 1})
    with pytest.raises(WorkflowMoveError):
        async with _engine(approvals) as engine:
            await update(engine.tx.connection, TABLE, UUID(draft["id"]), {"docstatus": 1})


async def test_a_system_document_still_skips_the_workflow(approvals: dict[str, Any]) -> None:
    """A receipt's stock entry does not wait for a workflow it never takes."""
    draft = await _create_widget(_boss(approvals), status="Active")
    await _drop_field(approvals)
    async with _engine(approvals) as engine:
        done = await sdk.submit_document(
            engine, WIDGET, UUID(draft["id"]), {"version": 1}, skip_workflow="a test"
        )
    assert (done["docstatus"], done["workflow_state"]) == (1, "Approved")


async def test_drafts_stay_editable_under_the_states_rules(approvals: dict[str, Any]) -> None:
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    waiting = await _create_widget(boss, status="Active")
    sent = await _transition(boss, waiting["id"], "Submit for Approval", waiting["version"])
    await _drop_field(approvals)
    await _upgrade()
    edited = await _request(
        boss, "PATCH", f"{RESOURCE}/{draft['id']}", json={"version": 1, "widget_name": "New"}
    )
    assert edited.status_code == 200, edited.text
    created = await _create_widget(boss)
    assert created["workflow_state"] == "Draft"
    # Waiting for approval still means: nobody edits.
    locked = await _request(
        boss,
        "PATCH",
        f"{RESOURCE}/{waiting['id']}",
        json={"version": sent.json()["version"], "widget_name": "New"},
    )
    assert locked.status_code == 403, locked.text


async def test_an_unreadable_workflow_still_locks_its_states(approvals: dict[str, Any]) -> None:
    """A rule this release refuses outright (a reserved name) opens nothing."""
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    await _place(approvals, draft["id"], 0, "Pending Approval")
    broken = _own_workflow(read_only=[])
    broken["transitions"][1]["name"] = "submit"
    await _store_workflow(approvals, broken)
    refused = await _transition(boss, draft["id"], "submit", draft["version"])
    assert INVALID in refused.json()["detail"]
    locked = await _request(
        boss, "PATCH", f"{RESOURCE}/{draft['id']}", json={"version": 1, "widget_name": "New"}
    )
    assert locked.status_code == 403, locked.text


@pytest.mark.parametrize("payload", [{}, {"states": "none"}, {"states": [7, {"name": 3}]}])
async def test_a_workflow_without_readable_states_blocks_too(
    approvals: dict[str, Any], payload: dict[str, Any]
) -> None:
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    await _store_workflow(approvals, payload)
    refused = await _transition(boss, draft["id"], "submit", draft["version"])
    assert INVALID in refused.json()["detail"]
    with pytest.raises(WorkflowMoveError):
        async with _engine(approvals) as engine:
            await update(
                engine.tx.connection,
                TABLE,
                UUID(draft["id"]),
                {"docstatus": 1, "workflow_state": None},
            )
    assert (await _create_widget(boss))["workflow_state"] is None


async def test_a_broken_workflow_keeps_its_field_locks(approvals: dict[str, Any]) -> None:
    """The locks that can still be read hold; one that cannot closes the state."""
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    broken = _own_workflow(read_only=["widget_name"], edit_roles=None)
    broken["transitions"][1]["name"] = "submit"
    path = f"{RESOURCE}/{draft['id']}"

    async def edit(locks: Any, **values: str) -> tuple[int, str]:
        broken["states"][0]["read_only"] = locks
        await _store_workflow(approvals, broken)
        answer = await _request(boss, "PATCH", path, json={"version": 1, **values})
        return answer.status_code, answer.text

    status, text = await edit(["widget_name"], widget_name="New")
    assert (status, "read-only in state 'Draft'" in text) == (400, True), text
    for unreadable in (["widget_name", 7], "widget_name", 7):
        assert (await edit(unreadable, status="Active"))[0] == 403
    assert (await edit(["widget_name"], status="Active"))[0] == 200


REVISE = {"name": "Revise", "from": "Rejected", "to": "Draft", "roles": ["Purchase User"]}


def _module_version(*steps: dict[str, Any], **roles: list[str]) -> dict[str, Any]:
    """The module's workflow in another version: more steps, other approvers."""
    workflow = copy.deepcopy(WORKFLOW)
    workflow["transitions"] += copy.deepcopy(list(steps))
    for step in workflow["transitions"]:
        step["roles"] = roles.get(step["name"], step["roles"])
    return workflow


async def _upgrade_module(
    shop: dict[str, Any], before: dict[str, Any], after: dict[str, Any]
) -> list[list[str]]:
    """An upgrade from one version to the next; the steps announced to the tenant."""
    await _set_workflow(before)
    async with _admin() as admin:
        steps = await load_module_steps(admin)
        await _set_workflow(after)
        await refresh_orphan_flags(admin)
        announced = await announce_new_steps(admin, steps)
    invalidate_all_cached()
    return [row["steps"] for row in announced if row["tenant_id"] == str(shop["tenant_id"])]


async def _own_copy(shop: dict[str, Any]) -> None:
    """The tenant's copy of the module's workflow, with one more lock."""
    own = copy.deepcopy(WORKFLOW)
    del own["entity"]
    own["states"][0]["read_only"].append(FIELD)
    saved = await _request(_boss(shop), "PUT", f"{META}/workflow", json=own)
    assert saved.status_code == 200, saved.text


async def test_a_new_module_step_is_offered_and_work_goes_on(approvals: dict[str, Any]) -> None:
    await _own_copy(approvals)
    announced = await _upgrade_module(approvals, _module_version(), _module_version(REVISE))
    assert announced == [["Revise: Rejected → Draft"]]
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    moved = await _transition(boss, draft["id"], "Submit for Approval", draft["version"])
    assert moved.status_code == 200, moved.text
    meta = (await _request(boss, "GET", META)).json()
    assert meta["workflow_problem"] is None
    assert [step["name"] for step in meta["workflow_offers"]] == ["Revise"]
    assert (await _request(boss, "GET", f"{META}/orphans")).json() == []
    # Announced once: the next upgrade brings nothing new.
    again = await _upgrade_module(approvals, _module_version(REVISE), _module_version(REVISE))
    assert again == []
    async with _admin() as admin:
        told = await admin.fetch(
            "SELECT payload FROM events.outbox WHERE tenant_id = $1 AND event_type = $2",
            approvals["tenant_id"],
            WORKFLOW_STEPS_EVENT,
        )
    assert [json.loads(row["payload"]) for row in told] == [
        {"entity": WIDGET, "steps": ["Revise: Rejected → Draft"]}
    ]
    # The designer takes it over: a copy with the step has nothing left to offer.
    designer = (await _request(boss, "GET", f"{META}/workflow")).json()
    [offered] = [step for step in designer["base"]["transitions"] if step["name"] == "Revise"]
    own = {key: designer["workflow"][key] for key in ("states", "transitions")}
    own["transitions"].append(offered)
    taken = await _request(boss, "PUT", f"{META}/workflow", json=own)
    assert taken.status_code == 200, taken.text
    assert (await _request(boss, "GET", META)).json()["workflow_offers"] == []


async def test_only_the_steps_of_this_upgrade_are_announced(approvals: dict[str, Any]) -> None:
    """A step the tenant left out on purpose is offered, not announced again."""
    await _own_copy(approvals)
    withdraw = {**REVISE, "name": "Withdraw", "from": "Pending Approval"}
    announced = await _upgrade_module(
        approvals, _module_version(REVISE), _module_version(REVISE, withdraw)
    )
    assert announced == [["Withdraw: Pending Approval → Draft"]]
    meta = (await _request(_boss(approvals), "GET", META)).json()
    assert [step["name"] for step in meta["workflow_offers"]] == ["Revise", "Withdraw"]


async def test_the_problem_is_told_in_the_readers_language(approvals: dict[str, Any]) -> None:
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    await _drop_field(approvals)
    in_hungarian = {"headers": {"Accept-Language": "hu"}}
    problem = f"a(z) „Draft” állapot ismeretlen mezőt zárol: {FIELD}"
    assert (await _request(boss, "GET", META, **in_hungarian)).json()["workflow_problem"] == problem
    designer = await _request(boss, "GET", f"{META}/workflow", **in_hungarian)
    assert designer.json()["orphan_reason"] == problem
    [listed] = (await _request(boss, "GET", f"{META}/orphans", **in_hungarian)).json()
    assert listed["orphan_reason"] == problem
    refused = await _request(
        boss,
        "POST",
        f"{RESOURCE}/{draft['id']}/actions/submit",
        json={"version": 1},
        **in_hungarian,
    )
    assert problem in refused.json()["detail"]


async def test_a_copy_looser_than_the_new_module_version_blocks(
    approvals: dict[str, Any],
) -> None:
    """The module took a role off a step, so the tenant's copy allows more than it."""
    await _own_copy(approvals)
    stricter = _module_version(REVISE, Approve=["Purchase Manager"])
    # It hears about the problem, not about the new step.
    assert await _upgrade_module(approvals, _module_version(), stricter) == []
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")  # the entity itself still works
    refused = await _transition(boss, draft["id"], "Submit for Approval", draft["version"])
    assert INVALID in refused.json()["detail"]
    assert "'Approve'" in refused.json()["detail"]


async def test_administrators_see_and_fix_it(approvals: dict[str, Any]) -> None:
    boss = _boss(approvals)
    draft = await _create_widget(boss, status="Active")
    await _drop_field(approvals)
    # Before any upgrade flags the row, the screens say so already.
    for upgraded in (False, True):
        if upgraded:
            await _upgrade()
            assert _of(await _upgrade(), approvals) == []  # told once
        designer = (await _request(boss, "GET", f"{META}/workflow")).json()
        assert FIELD in designer["orphan_reason"]
        assert designer["workflow"]["states"][0]["read_only"] == [FIELD]
        [listed] = (await _request(boss, "GET", f"{META}/orphans")).json()
        assert listed["kind"] == "workflow"
        assert FIELD in listed["orphan_reason"]
        assert FIELD in (await _request(boss, "GET", META)).json()["workflow_problem"]
    async with _admin() as admin:
        payloads = await admin.fetch(
            "SELECT payload FROM events.outbox WHERE tenant_id = $1 AND event_type = $2",
            approvals["tenant_id"],
            WORKFLOW_INVALID_EVENT,
        )
    [told] = [json.loads(row["payload"]) for row in payloads]
    assert told["entity"] == WIDGET
    assert FIELD in told["reason"]
    [message] = told["problem"]["messages"]
    assert message["args"]["field"] == FIELD

    fixed = await _request(boss, "PUT", f"{META}/workflow", json=_own_workflow(read_only=[]))
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["orphan_reason"] is None
    assert (await _request(boss, "GET", f"{META}/orphans")).json() == []
    moved = await _transition(boss, draft["id"], "Submit for Approval", draft["version"])
    assert moved.status_code == 200, moved.text


async def test_a_field_the_workflow_locks_cannot_be_deleted(approvals: dict[str, Any]) -> None:
    boss = _boss(approvals)
    refused = await _request(boss, "DELETE", f"{META}/custom-fields/{FIELD}")
    assert refused.status_code == 400, refused.text
    assert (await _request(boss, "GET", f"{META}/workflow")).json()["orphan_reason"] is None
    await _request(boss, "PUT", f"{META}/workflow", json=_own_workflow(read_only=[]))
    deleted = await _request(boss, "DELETE", f"{META}/custom-fields/{FIELD}")
    assert deleted.status_code == 204, deleted.text


async def test_a_broken_workflow_does_not_keep_other_fields_from_being_deleted(
    approvals: dict[str, Any],
) -> None:
    boss = _boss(approvals)
    field = {"name": "x_other", "type": "data", "label": "Other"}
    assert (await _request(boss, "POST", f"{META}/custom-fields", json=field)).is_success
    async with _admin() as admin:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND payload->>'name' = $2",
            approvals["tenant_id"],
            FIELD,
        )
    invalidate_all_cached()
    assert (await _request(boss, "GET", META)).json()["workflow_problem"] is not None
    deleted = await _request(boss, "DELETE", f"{META}/custom-fields/x_other")
    assert deleted.status_code == 204, deleted.text


async def test_a_record_rule_on_a_missing_field_hides_everything(
    approvals: dict[str, Any],
) -> None:
    """Record rules fail closed: the filter does not compile, so nothing is read."""
    rule = {
        "entity": WIDGET,
        "roles": [],
        "apply_to": ["read"],
        "filter": {"field": "x_gone", "op": "=", "value": "x"},
    }
    async with _admin() as admin:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload, is_orphaned)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb, true)",
            approvals["tenant_id"],
            WIDGET,
            json.dumps(rule),
        )
    refused = await _request(_boss(approvals), "GET", RESOURCE)
    assert refused.status_code == 400, refused.text


async def test_a_flagged_permission_rule_still_applies(approvals: dict[str, Any]) -> None:
    rights = (await _request(_boss(approvals), "GET", META)).json()["caller_rights"]
    assert rights["write"] is True
    from erp_core.permissions import RIGHTS

    rule = {
        "entity": WIDGET,
        "role": "Tenant Admin",
        "permlevel": 0,
        **{right: right == "read" for right in RIGHTS},
    }
    async with _admin() as admin:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload, is_orphaned)"
            " VALUES ($1, $2, 'permission_rule', $3::jsonb, true)",
            approvals["tenant_id"],
            WIDGET,
            json.dumps(rule),
        )
    app = _app_for(approvals["users"]["admin"], ("Tenant Admin",))
    assert (await _request(app, "GET", META)).json()["caller_rights"]["write"] is False


async def test_the_designer_refuses_a_workflow_that_never_submits(
    approvals: dict[str, Any],
) -> None:
    boss = _boss(approvals)
    drafts_only = {
        "states": [{"name": "New", "docstatus": 0}, {"name": "Checked", "docstatus": 0}],
        "transitions": [
            {"name": "Check", "from": "New", "to": "Checked", "roles": ["Tenant Admin"]}
        ],
    }
    preview = {"kind": "workflow", "workflow": {"workflow": "Triage", **drafts_only}}
    for method, path, body in (
        ("PUT", f"{META}/workflow", drafts_only),
        ("POST", f"{META}/customizations/preview", preview),
    ):
        refused = await _request(boss, method, path, json=body)
        assert refused.status_code == 400, refused.text
        assert "no state is a submitted one" in refused.json()["detail"]
    # Records that are never submitted may have such a workflow.
    async with _admin() as admin:
        await admin.execute("UPDATE meta.entity SET is_submittable = false WHERE key = $1", WIDGET)
    invalidate_all_cached()
    accepted = await _request(boss, "PUT", f"{META}/workflow", json=drafts_only)
    assert accepted.status_code == 200, accepted.text
