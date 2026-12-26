"""No route moves a workflow document but the workflow's transitions (issue #410).

The plain submit and every module write of ``docstatus`` or
``workflow_state`` run twice: against ``t99.Widget`` with its approval
workflow, where they must be refused, and with the workflow deactivated,
where they must keep working. Requests that carry either field are refused
always, so they run once, with the workflow. Then the rules around
it: cancel, amend, the system option, and workflows that change while
documents exist.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.lifecycle import run_workflow_transition
from erp_core import errors, sdk
from erp_core.controllers import ControllerRegistry
from erp_core.data import In, Table, insert, insert_many, raw_write, update, update_where, upsert
from erp_core.db import close_pool, engine_transaction_for
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.kernel._workflow_moves import WorkflowMove, WorkflowMoveError, workflow_move
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from fastapi import FastAPI
from test_workflow import (
    ADMIN_DSN,
    WIDGET,
    WORKFLOW,
    _app_for,
    _create_widget,
    _request,
    _transition,
    members,
)

pytestmark = pytest.mark.db

__all__ = ["members"]

TABLE = Table(
    "t99.widget",
    columns=("name", "widget_name", "docstatus", "workflow_state", "version", "modified_at"),
)
RESOURCE = f"/api/v1/resource/{WIDGET}"


@pytest_asyncio.fixture
async def shop(members: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The workflow tests' tenant, with ``t99.Widget`` submittable."""
    async with _admin() as admin:
        await admin.execute("UPDATE meta.entity SET is_submittable = true WHERE key = $1", WIDGET)
        invalidate_all_cached()
        yield members


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@asynccontextmanager
async def _admin() -> AsyncIterator[asyncpg.Connection]:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        yield admin
    finally:
        await admin.close()


async def _set_workflow(definition: dict[str, Any] | None) -> None:
    """Replace the widget's module workflow, or deactivate it (``None``)."""
    async with _admin() as admin:
        if definition is None:
            await admin.execute(
                "UPDATE meta.workflow SET is_active = false WHERE entity_key = $1", WIDGET
            )
        else:
            await admin.execute(
                "UPDATE meta.workflow SET is_active = true, definition = $2::jsonb"
                " WHERE entity_key = $1",
                WIDGET,
                json.dumps(definition),
            )
    invalidate_all_cached()


async def _place(shop: dict[str, Any], document_id: str, docstatus: int, state: str | None) -> None:
    """Put a document into a state past every rule, as an older release could."""
    async with _admin() as admin:
        await admin.execute(
            "UPDATE t99.widget SET docstatus = $3, workflow_state = $4"
            " WHERE id = $1 AND tenant_id = $2",
            UUID(document_id),
            shop["tenant_id"],
            docstatus,
            state,
        )


async def _stored(document_id: str) -> tuple[int, str | None]:
    async with _admin() as admin:
        row = await admin.fetchrow(
            "SELECT docstatus, workflow_state FROM t99.widget WHERE id = $1", UUID(document_id)
        )
    assert row is not None
    return row["docstatus"], row["workflow_state"]


@asynccontextmanager
async def _engine(shop: dict[str, Any]) -> AsyncIterator[EngineHandle]:
    """What module code gets: the tenant administrator's engine transaction."""
    member = shop["users"]["admin"]
    async with engine_transaction_for(
        user_id=str(member["user_id"]), tenant_id=str(member["tenant_id"]), principal_type="user"
    ) as tx:
        yield EngineHandle(
            tx=tx,
            registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
            tenant_id=member["tenant_id"],
            user_id=member["user_id"],
            roles=("Tenant Admin",),
        )


def _boss(shop: dict[str, Any]) -> FastAPI:
    """Holds every right on the widget, the plain submit and cancel included."""
    return _app_for(shop["users"]["admin"], ("Tenant Admin",))


async def _walk(app: FastAPI, *actions: str, **fields: Any) -> dict[str, Any]:
    document: dict[str, Any] = await _create_widget(app, status="Active", **fields)
    for action in actions:
        moved = await _transition(app, document["id"], action, document["version"])
        assert moved.status_code == 200, moved.text
        document = moved.json()
    return document


# ---------------------------------------------------------------------------
# The plain submit
# ---------------------------------------------------------------------------
async def test_plain_submit_names_the_callers_actions(shop: dict[str, Any]) -> None:
    app = _boss(shop)
    document = await _walk(app)

    refused = await _transition(app, document["id"], "submit", document["version"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["workflow_actions"] == ["Submit for Approval"]
    for told in (document["name"], WORKFLOW["workflow"], "Submit for Approval"):
        assert told in refused.json()["detail"]
    assert await _stored(document["id"]) == (0, "Draft")

    pending = await _transition(app, document["id"], "Submit for Approval", document["version"])
    refused = await _transition(app, document["id"], "submit", pending.json()["version"])
    assert refused.json()["details"]["workflow_actions"] == ["Approve", "Reject"]

    approved = await _transition(app, document["id"], "Approve", pending.json()["version"])
    again = await _transition(app, document["id"], "submit", approved.json()["version"])
    assert again.status_code == 400, again.text
    assert "already submitted" in again.json()["detail"]


async def test_plain_submit_checks_rights_then_version_then_workflow(shop: dict[str, Any]) -> None:
    document = await _walk(_boss(shop))
    async with _admin() as admin:
        await admin.execute(
            "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read,"
            " can_submit, can_cancel) VALUES ($1, 'Purchase Clerk', 0, 't99', TRUE, TRUE, TRUE)",
            WIDGET,
        )
    invalidate_all_cached()
    member = shop["users"]["visitor"]

    # No submit right: neither the version nor the workflow shows.
    for version in (document["version"], document["version"] + 1):
        blind = await _transition(
            _app_for(member, ("Purchase User",)), document["id"], "submit", version
        )
        assert blind.status_code == 403, blind.text
        assert "Approval" not in blind.text
    late = await _transition(_boss(shop), document["id"], "submit", document["version"] + 1)
    assert late.status_code == 409, late.text
    assert late.json()["details"]["current_version"] == document["version"]
    # The right to submit, but none to take a transition: no action is named.
    clerk = _app_for(member, ("Purchase Clerk", "Purchase User"))
    named = await _transition(clerk, document["id"], "submit", document["version"])
    assert named.json()["details"]["workflow_actions"] == ["Submit for Approval"]
    for roles in (("Purchase Clerk",), ("Purchase Clerk", "Visitor")):
        refused = await _transition(
            _app_for(member, roles), document["id"], "submit", document["version"]
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["details"]["workflow_actions"] == []
        assert "Submit for Approval" not in refused.text


async def test_a_transition_needs_the_write_right_to_be_named(shop: dict[str, Any]) -> None:
    """A role the transition lists, but no ``write``: the transition would answer 403."""
    document = await _walk(_boss(shop))
    async with _admin() as admin:
        await admin.execute(
            "UPDATE meta.permission SET can_write = false, can_submit = true"
            " WHERE entity_key = $1 AND role = 'Purchase User'",
            WIDGET,
        )
    invalidate_all_cached()
    app = _app_for(shop["users"]["purchaser"], ("Purchase User",))
    taken = await _transition(app, document["id"], "Submit for Approval", document["version"])
    assert taken.status_code == 403, taken.text
    refused = await _transition(app, document["id"], "submit", document["version"])
    assert refused.json()["details"]["workflow_actions"] == []


async def test_a_read_share_names_no_action(shop: dict[str, Any]) -> None:
    """The role may submit and take transitions, but not on a document only shared to be read."""
    document = await _walk(_boss(shop))
    member = shop["users"]["purchaser"]
    async with _admin() as admin:
        await admin.execute(
            "UPDATE meta.permission SET can_read = false, can_write = true, can_submit = true"
            " WHERE entity_key = $1 AND role = 'Purchase User'",
            WIDGET,
        )
        await admin.execute(
            "INSERT INTO core.doc_share"
            " (tenant_id, entity_key, document_id, shared_with_user_id, can_submit)"
            " VALUES ($1, $2, $3, $4, TRUE)",
            shop["tenant_id"],
            WIDGET,
            UUID(document["id"]),
            member["user_id"],
        )
    invalidate_all_cached()
    app = _app_for(member, ("Purchase User",))
    taken = await _transition(app, document["id"], "Submit for Approval", document["version"])
    assert taken.status_code == 403, taken.text
    refused = await _transition(app, document["id"], "submit", document["version"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["workflow_actions"] == []


# ---------------------------------------------------------------------------
# Every other route, with and without a workflow
# ---------------------------------------------------------------------------
type ApiRoute = Callable[[FastAPI, dict[str, Any]], Awaitable[Any]]
type WriteRoute = Callable[[EngineHandle, UUID], Awaitable[Any]]


API_ROUTES: dict[str, ApiRoute] = {
    "submit": lambda app, doc: _transition(app, doc["id"], "submit", doc["version"]),
    "submit with the system option in the body": lambda app, doc: _transition(
        app, doc["id"], "submit", doc["version"], skip_workflow="because"
    ),
    "submit with the system option in the query": lambda app, doc: _request(
        app,
        "POST",
        f"{RESOURCE}/{doc['id']}/actions/submit?skip_workflow=because",
        json={"version": doc["version"]},
    ),
}

#: Never allowed, workflow or not: these fields are no client's to write.
CLOSED_ROUTES: dict[str, ApiRoute] = {
    f"{name} {field}": route
    for field, value in (("docstatus", 1), ("workflow_state", "Approved"))
    for name, route in (
        (
            "patch",
            lambda app, doc, field=field, value=value: _request(
                app,
                "PATCH",
                f"{RESOURCE}/{doc['id']}",
                json={"version": doc["version"], field: value},
            ),
        ),
        (
            "create",
            lambda app, doc, field=field, value=value: _request(
                app, "POST", RESOURCE, json={"widget_name": "Sneaky", field: value}
            ),
        ),
        (
            "bulk update",
            lambda app, doc, field=field, value=value: _request(
                app,
                "POST",
                f"{RESOURCE}/bulk",
                json={
                    "mode": "update",
                    "items": [{"id": doc["id"], "version": doc["version"], field: value}],
                },
            ),
        ),
        (
            "bulk create",
            lambda app, doc, field=field, value=value: _request(
                app,
                "POST",
                f"{RESOURCE}/bulk",
                json={"mode": "create", "items": [{"widget_name": "Sneaky", field: value}]},
            ),
        ),
    )
}


async def _upsert_submitted(engine: EngineHandle, document_id: UUID) -> Any:
    values = {"id": document_id, "name": "WDG-X", "widget_name": "Sneaky", "docstatus": 1}
    return await upsert(
        engine.tx.connection, TABLE, values, conflict=["id"], update={"docstatus": 1}
    )


WRITE_ROUTES: dict[str, WriteRoute] = {
    "sdk submit": lambda engine, document_id: sdk.submit_document(
        engine, WIDGET, document_id, {"version": 1}
    ),
    "update": lambda engine, document_id: update(
        engine.tx.connection, TABLE, document_id, {"docstatus": 1}
    ),
    "update with the state": lambda engine, document_id: update(
        engine.tx.connection, TABLE, document_id, {"docstatus": 1, "workflow_state": "Approved"}
    ),
    "update of the state alone": lambda engine, document_id: update(
        engine.tx.connection, TABLE, document_id, {"workflow_state": "Pending Approval"}
    ),
    "update_where": lambda engine, document_id: update_where(
        engine.tx.connection, TABLE, {"docstatus": 1}, {"id": document_id}
    ),
    "upsert": _upsert_submitted,
    "insert submitted": lambda engine, _: insert(
        engine.tx.connection,
        TABLE,
        {"name": "WDG-Y", "widget_name": "Sneaky", "docstatus": 1, "workflow_state": "Approved"},
    ),
    "insert in a later state": lambda engine, _: insert(
        engine.tx.connection,
        TABLE,
        {"name": "WDG-Y", "widget_name": "Sneaky", "workflow_state": "Pending Approval"},
    ),
    "raw update": lambda engine, document_id: raw_write(
        engine.tx.connection,
        TABLE,
        "UPDATE t99.widget SET docstatus = 1 WHERE tenant_id = $1 AND id = $2 RETURNING *",
        engine.tenant_id,
        document_id,
        op="update",
        pre_read={"id": document_id},
    ),
    "raw insert": lambda engine, _: raw_write(
        engine.tx.connection,
        TABLE,
        "INSERT INTO t99.widget (tenant_id, name, widget_name, docstatus)"
        " VALUES ($1, 'WDG-Z', 'Sneaky', 1) RETURNING *",
        engine.tenant_id,
        op="insert",
    ),
}


async def _count(shop: dict[str, Any]) -> int:
    async with _admin() as admin:
        return int(
            await admin.fetchval(
                "SELECT count(*) FROM t99.widget WHERE tenant_id = $1", shop["tenant_id"]
            )
        )


@pytest.mark.parametrize("route", [*API_ROUTES, *CLOSED_ROUTES])
async def test_api_routes_are_refused_under_a_workflow(shop: dict[str, Any], route: str) -> None:
    app = _boss(shop)
    document = await _walk(app)
    refused = await {**API_ROUTES, **CLOSED_ROUTES}[route](app, document)
    assert refused.status_code == 400, refused.text
    assert await _stored(document["id"]) == (0, "Draft")
    assert await _count(shop) == 1


@pytest.mark.parametrize("route", API_ROUTES)
async def test_api_routes_work_without_a_workflow(shop: dict[str, Any], route: str) -> None:
    await _set_workflow(None)
    app = _boss(shop)
    document = await _walk(app)
    done = await API_ROUTES[route](app, document)
    assert done.status_code == 200, done.text
    assert await _stored(document["id"]) == (1, None)


@pytest.mark.parametrize("route", WRITE_ROUTES)
async def test_module_writes_are_refused_under_a_workflow(shop: dict[str, Any], route: str) -> None:
    document = await _walk(_boss(shop))
    async with _engine(shop) as engine:
        # Caught here, the transaction goes on and commits: the write is undone alone.
        with pytest.raises(errors.ValidationError) as caught:
            await WRITE_ROUTES[route](engine, UUID(document["id"]))
    assert isinstance(caught.value, WorkflowMoveError) == (route != "sdk submit")
    assert await _stored(document["id"]) == (0, "Draft")
    assert await _count(shop) == 1


@pytest.mark.parametrize("route", WRITE_ROUTES)
async def test_module_writes_work_without_a_workflow(shop: dict[str, Any], route: str) -> None:
    await _set_workflow(None)
    document = await _walk(_boss(shop))
    async with _engine(shop) as engine:
        assert await WRITE_ROUTES[route](engine, UUID(document["id"]))


async def test_a_declared_move_covers_that_move_only(shop: dict[str, Any]) -> None:
    app = _boss(shop)
    one, other = await _walk(app), await _walk(app)
    async with _engine(shop) as engine:
        connection = engine.tx.connection
        move = WorkflowMove(engine.tenant_id, WIDGET, UUID(one["id"]), 0, "Pending Approval")
        with workflow_move(move):
            for document_id, state in (
                (other["id"], "Pending Approval"),
                (one["id"], "Rejected"),
            ):
                with pytest.raises(WorkflowMoveError):
                    await update(connection, TABLE, UUID(document_id), {"workflow_state": state})
            assert await update(
                connection, TABLE, UUID(one["id"]), {"workflow_state": "Pending Approval"}
            )
        with pytest.raises(WorkflowMoveError):
            await update(connection, TABLE, UUID(one["id"]), {"workflow_state": "Draft"})


async def test_the_scope_and_lifetime_of_a_declared_move(shop: dict[str, Any]) -> None:
    app = _boss(shop)
    one, two = await _walk(app), await _walk(app)
    async with _engine(shop) as engine:
        connection = engine.tx.connection
        move = WorkflowMove(engine.tenant_id, WIDGET, UUID(one["id"]), 0, "Pending Approval")
        write = {"workflow_state": move.state}
        for other in (
            replace(move, docstatus=1),
            replace(move, entity="t99.Other"),
            replace(move, tenant_id=uuid4()),
        ):
            with workflow_move(other), pytest.raises(WorkflowMoveError):
                await update(connection, TABLE, move.document_id, write)
        # The declared row does not vouch for the others, wherever it stands in the statement.
        both = [move.document_id, UUID(two["id"])]
        for document_id in both:
            declared = replace(move, document_id=document_id)
            with workflow_move(declared), pytest.raises(WorkflowMoveError):
                await update_where(connection, TABLE, write, {"id": In(both)})
        # The same move, after its block.
        with pytest.raises(WorkflowMoveError):
            await update(connection, TABLE, move.document_id, write)
        # A proper new row does not vouch for the rest of its batch.
        good = {"name": "ok", "widget_name": "a", "docstatus": 0, "workflow_state": "Draft"}
        bad = {"name": "bad", "widget_name": "b", "docstatus": 1, "workflow_state": "Approved"}
        with pytest.raises(WorkflowMoveError):
            await insert_many(connection, TABLE, [good, bad])


async def test_a_hook_cannot_store_the_move_it_runs_in(shop: dict[str, Any]) -> None:
    """Only the engine's own write is declared, not the module code around it."""
    document = await _walk(_boss(shop))

    async def store(doc: Any, ctx: Any) -> None:
        await update(ctx.engine.tx.connection, TABLE, ctx.document_id, dict(doc))

    async with _engine(shop) as engine:
        engine.registries.hooks.register(WIDGET, "on_submit", store)
        with pytest.raises(WorkflowMoveError):
            await sdk.submit_document(
                engine, WIDGET, UUID(document["id"]), {"version": 1}, skip_workflow="why"
            )


async def test_a_module_refuses_a_step_before_its_condition(shop: dict[str, Any]) -> None:
    """``before_transition`` describes the step, and its message beats the condition's."""
    definition = copy.deepcopy(WORKFLOW)
    [send] = [t for t in definition["transitions"] if t["name"] == "Submit for Approval"]
    send.update(roles=["Tenant Admin"], condition="doc.status == 'Nothing'")
    await _set_workflow(definition)
    document = await _walk(_boss(shop))
    seen: list[Any] = []

    async def refuse(doc: Any, ctx: Any) -> None:
        seen.append((dict(doc), ctx.document_id))
        raise errors.ValidationError("say why")

    async with _engine(shop) as engine:
        engine.registries.hooks.register(WIDGET, "before_transition", refuse)
        with pytest.raises(errors.ValidationError, match="say why"):
            await run_workflow_transition(
                engine, WIDGET, UUID(document["id"]), send["name"], {"version": 1}
            )
    step = {"transition": send["name"], "from_state": "Draft", "to_state": send["to"]}
    assert seen == [({**step, "docstatus": 0}, UUID(document["id"]))]


async def test_a_submit_in_progress_does_not_pass_a_new_workflow(shop: dict[str, Any]) -> None:
    """The workflow is activated after the submit loaded the entity without one."""
    await _set_workflow(None)
    document = await _walk(_boss(shop))

    async def activate(doc: Any, ctx: Any) -> None:
        await _set_workflow(WORKFLOW)

    async with _engine(shop) as engine:
        engine.registries.hooks.register(WIDGET, "before_submit", activate)
        with pytest.raises(WorkflowMoveError):
            await sdk.submit_document(engine, WIDGET, UUID(document["id"]), {"version": 1})
    assert await _stored(document["id"]) == (0, None)


async def test_other_writes_and_new_drafts_pass(shop: dict[str, Any]) -> None:
    document = await _walk(_boss(shop), "Submit for Approval")
    async with _engine(shop) as engine:
        connection = engine.tx.connection
        assert await update(connection, TABLE, UUID(document["id"]), {"widget_name": "Renamed"})
        for state in (None, "Draft"):
            values = {"name": uuid4().hex, "widget_name": "New", "workflow_state": state}
            assert await insert(connection, TABLE, values)


# ---------------------------------------------------------------------------
# Cancel and amend
# ---------------------------------------------------------------------------
async def test_plain_cancel_is_refused_when_the_workflow_cancels(shop: dict[str, Any]) -> None:
    app = _boss(shop)
    document = await _walk(app, "Submit for Approval", "Approve")
    refused = await _transition(app, document["id"], "cancel", document["version"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["workflow_actions"] == ["Cancel"]
    late = await _transition(app, document["id"], "cancel", document["version"] - 1)
    assert late.status_code == 409, late.text
    assert await _stored(document["id"]) == (1, "Approved")
    # The workflow is the answer in every state, a draft's included.
    draft = await _walk(app)
    refused = await _transition(app, draft["id"], "cancel", draft["version"])
    assert refused.json()["details"]["workflow_actions"] == ["Submit for Approval"]


def _without_cancel() -> dict[str, Any]:
    workflow = copy.deepcopy(WORKFLOW)
    workflow["states"] = [item for item in workflow["states"] if item["docstatus"] != 2]
    workflow["transitions"] = [item for item in workflow["transitions"] if item["name"] != "Cancel"]
    return workflow


async def test_plain_cancel_stays_when_the_workflow_has_none(shop: dict[str, Any]) -> None:
    await _set_workflow(_without_cancel())
    app = _boss(shop)
    document = await _walk(app, "Submit for Approval", "Approve")
    # The cancel right decides, not the workflow's roles.
    manager = _app_for(shop["users"]["manager"], ("Purchase Manager",))
    denied = await _transition(manager, document["id"], "cancel", document["version"])
    assert denied.status_code == 403, denied.text
    cancelled = await _transition(app, document["id"], "cancel", document["version"])
    assert cancelled.status_code == 200, cancelled.text
    assert await _stored(document["id"]) == (2, None)


async def test_an_amendment_starts_in_the_initial_state(shop: dict[str, Any]) -> None:
    app = _boss(shop)
    document = await _walk(app, "Submit for Approval", "Approve", "Cancel")
    amended = await _transition(app, document["id"], "amend", document["version"])
    assert amended.status_code == 200, amended.text
    assert (amended.json()["docstatus"], amended.json()["workflow_state"]) == (0, "Draft")
    assert await _stored(amended.json()["id"]) == (0, "Draft")
    refused = await _transition(app, amended.json()["id"], "submit", amended.json()["version"])
    assert refused.status_code == 400, refused.text


# ---------------------------------------------------------------------------
# System code
# ---------------------------------------------------------------------------
async def _skips(document_id: str) -> list[dict[str, Any]]:
    async with _admin() as admin:
        # Rows of one transaction share created_at; the time-ordered id keeps their order.
        rows = await admin.fetch(
            "SELECT actor, diff FROM audit.change_log WHERE entity = 't99.widget'"
            " AND document_id = $1 AND action = 'workflow_skip' ORDER BY created_at, id",
            UUID(document_id),
        )
    return [{"actor": row["actor"], **json.loads(row["diff"])} for row in rows]


async def test_a_system_submit_and_cancel_are_audited(shop: dict[str, Any]) -> None:
    document = await _walk(_boss(shop))
    document_id = UUID(document["id"])
    async with _engine(shop) as engine:
        for blank in ("", "  "):
            for call in (sdk.submit_document, sdk.cancel_document):
                with pytest.raises(errors.ValidationError, match="reason"):
                    await call(engine, WIDGET, document_id, {"version": 1}, skip_workflow=blank)
        submitted = await sdk.submit_document(
            engine, WIDGET, document_id, {"version": 1}, skip_workflow="posted by a test"
        )
        assert (submitted["docstatus"], submitted["workflow_state"]) == (1, "Approved")
        cancelled = await sdk.cancel_document(
            engine,
            WIDGET,
            document_id,
            {"version": submitted["version"]},
            skip_workflow="reversed by a test",
        )
        assert (cancelled["docstatus"], cancelled["workflow_state"]) == (2, "Cancelled")
    actor = shop["users"]["admin"]["user_id"]
    assert await _skips(document["id"]) == [
        {
            "actor": actor,
            "reason": "posted by a test",
            "action": "submit",
            "from_state": "Draft",
            "to_state": "Approved",
        },
        {
            "actor": actor,
            "reason": "reversed by a test",
            "action": "cancel",
            "from_state": "Approved",
            "to_state": "Cancelled",
        },
    ]
    timeline = await _request(_boss(shop), "GET", f"{RESOURCE}/{document['id']}/timeline")
    kinds = [item["kind"] for item in timeline.json()["items"] if item["action"] == "workflow_skip"]
    assert kinds == ["system", "system"]
    manager = _app_for(shop["users"]["manager"], ("Purchase Manager",))
    seen = await _request(manager, "GET", f"{RESOURCE}/{document['id']}/timeline")
    assert seen.status_code == 200, seen.text
    assert "workflow_skip" not in {item["action"] for item in seen.json()["items"]}
    async with _admin() as admin:
        events = await admin.fetch(
            "SELECT event_type, payload->>'workflow_skipped' AS why FROM events.outbox"
            " WHERE document_id = $1 AND payload ? 'workflow_skipped' ORDER BY event_type",
            document_id,
        )
    assert [tuple(row) for row in events] == [
        (f"{WIDGET}.cancelled", "reversed by a test"),
        (f"{WIDGET}.submitted", "posted by a test"),
    ]


async def test_a_system_cancel_skips_nothing_when_the_workflow_does_not_cancel(
    shop: dict[str, Any],
) -> None:
    await _set_workflow(_without_cancel())
    document = await _walk(_boss(shop), "Submit for Approval", "Approve")
    body = {"version": document["version"]}
    async with _engine(shop) as engine:
        await sdk.cancel_document(engine, WIDGET, UUID(document["id"]), body, skip_workflow="why")
    assert await _stored(document["id"]) == (2, None)
    assert await _skips(document["id"]) == []


async def test_the_system_option_leaves_the_callers_rights(shop: dict[str, Any]) -> None:
    document = await _walk(_boss(shop))
    async with _engine(shop) as engine:
        engine.roles = ("Purchase User",)
        with pytest.raises(errors.PermissionDenied):
            await sdk.submit_document(
                engine, WIDGET, UUID(document["id"]), {"version": 1}, skip_workflow="why"
            )


async def test_the_system_option_is_silent_without_a_workflow(shop: dict[str, Any]) -> None:
    await _set_workflow(None)
    document = await _walk(_boss(shop))
    async with _engine(shop) as engine:
        await sdk.submit_document(
            engine, WIDGET, UUID(document["id"]), {"version": 1}, skip_workflow="why"
        )
    assert await _skips(document["id"]) == []


# ---------------------------------------------------------------------------
# Workflows that come, go and change while documents exist
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("state", [None, "Gone", "Approved"])
async def test_a_draft_without_a_place_starts_over(shop: dict[str, Any], state: str | None) -> None:
    """Older than the workflow, in a removed state, or in one that is no draft state now."""
    app = _boss(shop)
    document = await _walk(app)
    await _place(shop, document["id"], 0, state)
    locked = await _request(
        app, "PATCH", f"{RESOURCE}/{document['id']}", json={"version": 1, "email": "a@example.com"}
    )
    assert locked.status_code == 400, locked.text  # Draft holds the email read-only
    skipped = await _transition(app, document["id"], "Approve", 1)
    assert skipped.status_code == 400, skipped.text
    moved = await _transition(app, document["id"], "Submit for Approval", 1)
    assert moved.status_code == 200, moved.text
    assert await _stored(document["id"]) == (0, "Pending Approval")


@pytest.mark.parametrize("state", [None, "Gone", "Draft"])
async def test_a_submitted_document_without_a_place_can_only_be_cancelled(
    shop: dict[str, Any], state: str | None
) -> None:
    """``Draft`` with docstatus 1 is what the plain submit used to leave behind."""
    app = _boss(shop)
    document = await _walk(app)
    await _place(shop, document["id"], 1, state)
    refused = await _transition(app, document["id"], "cancel", 1)
    assert refused.json()["details"]["workflow_actions"] == ["Cancel"]
    for action in ("Submit for Approval", "Approve"):
        invalid = await _transition(app, document["id"], action, 1)
        assert invalid.status_code == 400, invalid.text
    outsider = _app_for(shop["users"]["purchaser"], ("Purchase User",))
    denied = await _transition(outsider, document["id"], "Cancel", 1)
    assert denied.status_code == 403, denied.text
    cancelled = await _transition(app, document["id"], "Cancel", 1)
    assert cancelled.status_code == 200, cancelled.text
    assert await _stored(document["id"]) == (2, "Cancelled")


async def test_a_plain_submit_clears_the_state_of_a_workflow_that_is_gone(
    shop: dict[str, Any],
) -> None:
    app = _boss(shop)
    document = await _walk(app, "Submit for Approval")
    await _set_workflow(None)
    submitted = await _transition(app, document["id"], "submit", document["version"])
    assert submitted.status_code == 200, submitted.text
    assert await _stored(document["id"]) == (1, None)


async def test_one_action_name_can_leave_several_states(shop: dict[str, Any]) -> None:
    """The document's own state picks the transition, and with it the roles."""
    workflow = copy.deepcopy(WORKFLOW)
    workflow["transitions"].append(
        {
            "name": "Submit for Approval",
            "from": "Rejected",
            "to": "Pending Approval",
            "roles": ["Purchase Manager"],
        }
    )
    await _set_workflow(workflow)
    purchaser = _app_for(shop["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(shop["users"]["manager"], ("Purchase Manager",))
    document = await _walk(purchaser, "Submit for Approval")
    rejected = await _transition(
        manager, document["id"], "Reject", document["version"], comment="No"
    )
    version = rejected.json()["version"]
    refused = await _transition(purchaser, document["id"], "Submit for Approval", version)
    assert refused.status_code == 403, refused.text
    again = await _transition(manager, document["id"], "Submit for Approval", version)
    assert again.status_code == 200, again.text
    assert again.json()["workflow_state"] == "Pending Approval"
