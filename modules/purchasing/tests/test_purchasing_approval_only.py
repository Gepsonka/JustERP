"""An order is approved through its workflow, or not at all (issue #410).

The amount rule (a Director approves orders above 100,000) holds only if no
other route submits an order; and a workflow a tenant puts on stock entries
must not stop receipts, whose entry the system posts itself.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from purchasing_helpers import ADMIN_DSN, api_request, app_for
from test_purchasing_flow import (
    MAKE_RECEIPT,
    ORDER,
    RECEIPT,
    _approve,
    _bin_qty,
    _seed_masters,
    _seed_order,
    _transition,
)

pytestmark = pytest.mark.db

STOCK_ENTRY = "inventory.StockEntry"


async def test_no_route_avoids_the_director(purchasing_tenants: dict[str, Any]) -> None:
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], ("Purchase Manager", "Purchase User", "Stock Manager"))
    owner = app_for(users["admin"], ("Tenant Admin", "Purchase Manager"))
    masters = await _seed_masters(owner, tag="LIMIT")
    line = {"item": masters["item"]["id"], "qty": "1", "rate": "100000.01"}
    order = await _seed_order(manager, masters, lines=[line])
    assert order["approval_cents"] == 10_000_001
    path = f"/api/v1/resource/{ORDER}"

    async def refused(app: Any, version: int) -> None:
        assert (await _transition(app, ORDER, order["id"], "submit", version)).status_code == 400
        for field, value in (("docstatus", 1), ("workflow_state", "Approved")):
            attempts = [
                ("PATCH", f"{path}/{order['id']}", {"version": version, field: value}),
                (
                    "POST",
                    f"{path}/bulk",
                    {
                        "mode": "update",
                        "items": [{"id": order["id"], "version": version, field: value}],
                    },
                ),
                (
                    "POST",
                    path,
                    {
                        "supplier": masters["supplier"]["id"],
                        "order_date": "2026-03-01",
                        "lines": [line],
                        field: value,
                    },
                ),
            ]
            for method, url, body in attempts:
                answer = await api_request(app, method, url, json=body)
                # Pending Approval lets nobody edit: 403 there, 400 before.
                assert answer.status_code in (400, 403), (method, url, answer.text)

    for app in (manager, owner):
        await refused(app, order["version"])
    pending = await _transition(
        manager, ORDER, order["id"], "Submit for Approval", order["version"]
    )
    version = pending.json()["version"]
    for app in (manager, owner):
        await refused(app, version)
        approve = await _transition(app, ORDER, order["id"], "Approve", version)
        assert approve.status_code == 400, approve.text
        # Lowering the recorded value is an edit, and nobody edits now.
        lowered = await api_request(
            app, "PATCH", f"{path}/{order['id']}", json={"version": version, "approval_cents": 1}
        )
        assert lowered.status_code in (400, 403), lowered.text

    listed = await api_request(owner, "GET", path)
    states = [(item["docstatus"], item["workflow_state"]) for item in listed.json()["items"]]
    assert states == [(0, "Pending Approval")]
    director = app_for(users["director"], ("Director",))
    approved = await _transition(director, ORDER, order["id"], "Approve (Director)", version)
    assert approved.json()["docstatus"] == 1, approved.text


async def test_an_order_is_cancelled_by_its_workflow_and_amended_as_a_draft(
    purchasing_tenants: dict[str, Any],
) -> None:
    member = purchasing_tenants["users"]["manager"]
    manager = app_for(member, ("Purchase Manager", "Purchase User", "Stock Manager"))
    order = await _approve(
        manager, await _seed_order(manager, await _seed_masters(manager, tag="CXL"))
    )
    plain = await _transition(manager, ORDER, order["id"], "cancel", order["version"])
    assert plain.status_code == 400, plain.text
    assert plain.json()["details"]["workflow_actions"] == ["Cancel"]
    cancelled = await _transition(manager, ORDER, order["id"], "Cancel", order["version"])
    assert cancelled.status_code == 200, cancelled.text
    amended = await _transition(manager, ORDER, order["id"], "amend", cancelled.json()["version"])
    assert amended.status_code == 200, amended.text
    assert amended.json()["workflow_state"] == "Draft"
    assert amended.json()["approval_cents"] == order["approval_cents"]


async def test_receipts_post_stock_under_a_stock_entry_workflow(
    purchasing_tenants: dict[str, Any],
) -> None:
    tenant_id = purchasing_tenants["tenant_id"]
    member = purchasing_tenants["users"]["manager"]
    manager = app_for(member, ("Purchase Manager", "Purchase User", "Stock Manager"))
    workflow = {
        "workflow": "Stock approval",
        "states": [
            {"name": "New", "docstatus": 0},
            {"name": "Posted", "docstatus": 1},
            {"name": "Reversed", "docstatus": 2},
        ],
        "transitions": [
            {"name": "Post", "from": "New", "to": "Posted", "roles": ["Stock Boss"]},
            {"name": "Reverse", "from": "Posted", "to": "Reversed", "roles": ["Stock Boss"]},
        ],
    }
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'workflow', $3::jsonb)",
            tenant_id,
            STOCK_ENTRY,
            json.dumps(workflow),
        )
        masters = await _seed_masters(manager, tag="STK")
        order = await _approve(manager, await _seed_order(manager, masters))
        made = await api_request(
            manager,
            "POST",
            MAKE_RECEIPT.format(id=order["id"]),
            json={"warehouse": masters["warehouse"]["id"], "posting_date": "2026-03-05"},
        )
        receipt_id = made.json()["receipt"]["id"]
        submitted = await _transition(manager, RECEIPT, receipt_id, "submit", 1)
        assert submitted.status_code == 200, submitted.text
        warehouse, item = masters["warehouse"]["id"], masters["item"]["id"]
        assert await _bin_qty(tenant_id, warehouse, item) == 10

        entry_id = submitted.json()["stock_entry"]
        entry_url = f"/api/v1/resource/{STOCK_ENTRY}/{entry_id}"
        entry = (await api_request(manager, "GET", entry_url)).json()
        assert (entry["docstatus"], entry["workflow_state"]) == (1, "Posted")
        # By hand the same entry stays under its workflow.
        by_hand = await _transition(manager, STOCK_ENTRY, entry_id, "cancel", entry["version"])
        assert by_hand.status_code == 400, by_hand.text

        cancelled = await _transition(
            manager, RECEIPT, receipt_id, "cancel", submitted.json()["version"]
        )
        assert cancelled.status_code == 200, cancelled.text
        assert await _bin_qty(tenant_id, warehouse, item) == 0
        rows = await admin.fetch(
            "SELECT diff->>'reason' AS reason FROM audit.change_log WHERE tenant_id = $1"
            " AND document_id = $2 AND action = 'workflow_skip' ORDER BY created_at",
            tenant_id,
            UUID(entry_id),
        )
        assert [row["reason"] for row in rows] == [
            "stock entry posted by a submitted purchase receipt",
            "stock entry reversed by a cancelled purchase receipt",
        ]
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.close()


async def test_people_read_states_steps_and_roles_in_their_language(
    purchasing_tenants: dict[str, Any],
) -> None:
    """Only what is shown changes: the names stay what documents store (#538)."""
    app = app_for(purchasing_tenants["users"]["manager"], ("Purchase Manager",))
    seen: dict[str, tuple[Any, Any]] = {}
    for language in ("en", "hu"):
        headers = {"Accept-Language": language}
        meta = await api_request(app, "GET", f"/api/v1/meta/{ORDER}", headers=headers)
        workflow = meta.json()["workflow"]
        texts = await api_request(app, "GET", f"/api/v1/meta/strings?language={language}")
        seen[language] = (
            {
                item["name"]: item.get("label")
                for item in workflow["states"] + workflow["transitions"]
            },
            texts.json()["strings"].get("roles.Stock Manager"),
        )
    names = seen["en"][0]
    assert set(names.values()) == {None}
    # ``inventory`` has no frontend, so the browser has only this.
    assert seen["en"][1] == "Stock Manager"
    assert seen["hu"][1] == "Raktárvezető"
    assert seen["hu"][0].keys() == names.keys()
    assert seen["hu"][0]["Pending Approval"] == "Jóváhagyásra vár"
    assert seen["hu"][0]["Submit for Approval"] == "Beküldés jóváhagyásra"
